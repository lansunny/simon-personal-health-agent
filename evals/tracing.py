"""仅评测进程启用的观测适配器；不修改角色提示词、路由和业务判定。"""
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from datetime import datetime, date
import hashlib
import io
import json
from pathlib import Path
import sys
import threading
import time
from unittest.mock import patch
from uuid import uuid4

ACTIVE = ContextVar('simon_eval_trace', default=None)
ROLE = ContextVar('simon_eval_role', default='')


class EvaluationLimit(RuntimeError): pass


class RunBudget:
    def __init__(self, maximum=180):
        self.maximum, self.used = maximum, 0
        self.lock = threading.Lock()
    def reserve(self):
        with self.lock:
            if self.used >= self.maximum: raise EvaluationLimit('评测模型请求总上限已到达')
            self.used += 1


class Trace:
    def __init__(self, case, budget):
        self.trace_id, self.case_id = uuid4().hex, case['id']
        self.events, self.lock, self.tool_names, self.budget = [], threading.Lock(), {}, budget
        self.started = time.perf_counter()
    def emit(self, kind, **body):
        event = {'trace_id': self.trace_id, 'case_id': self.case_id, 'event': kind,
                 'role': ROLE.get(), 'elapsed_ms': round((time.perf_counter()-self.started)*1000, 3), **body}
        with self.lock:self.events.append(event)


@contextmanager
def observe_runtime():
    from app.multi_agent.runners import deepseek
    from app.multi_agent.tools import ToolBinding
    from langgraph.pregel import Pregel
    from langchain_core.callbacks import BaseCallbackHandler
    original_open, original_run = deepseek.urlopen, deepseek.DeepSeekRunner.run
    original_spec, original_call, original_invoke = ToolBinding.spec, ToolBinding.call, Pregel.invoke
    class NodeTrace(BaseCallbackHandler):
        def on_chain_start(self, serialized, inputs, *, run_id, parent_run_id=None, **kwargs):
            current = ACTIVE.get()
            if current:current.emit('node.start', node=kwargs.get('name') or (serialized or {}).get('name', ''), span_id=str(run_id), parent_span_id=str(parent_run_id or ''))
        def on_chain_end(self, outputs, *, run_id, **kwargs):
            current=ACTIVE.get()
            if current:current.emit('node.end', span_id=str(run_id))
        def on_chain_error(self, error, *, run_id, **kwargs):
            current=ACTIVE.get()
            if current:current.emit('node.error', span_id=str(run_id), error_type=type(error).__name__)
    def invoke(self, input, config=None, *args, **kwargs):
        current=ACTIVE.get()
        if current:
            config=dict(config or {});config['callbacks']=[*(config.get('callbacks') or []),NodeTrace()]
            current.emit('graph.start', thread_id=config.get('configurable',{}).get('thread_id'))
        return original_invoke(self,input,config,*args,**kwargs)
    def request_open(request, *args, **kwargs):
        current=ACTIVE.get()
        if not current:return original_open(request,*args,**kwargs)
        current.budget.reserve(); started=time.perf_counter()
        payload=json.loads(request.data)
        current.emit('model.start', model=payload.get('model'), request_index=current.budget.used,
                     prompt_sha256=hashlib.sha256(request.data).hexdigest())
        try:
            with original_open(request,*args,**kwargs) as response:content=response.read()
            body=json.loads(content)
            current.emit('model.end', duration_ms=round((time.perf_counter()-started)*1000,3),
                         model=body.get('model'), usage=body.get('usage'), finish_reason=body.get('choices',[{}])[0].get('finish_reason'))
            for call in body.get('choices',[{}])[0].get('message',{}).get('tool_calls') or []:
                current.emit('tool.requested', name=call.get('function',{}).get('name'), arguments=call.get('function',{}).get('arguments'))
            return io.BytesIO(content)
        except Exception as exc:
            current.emit('model.error', duration_ms=round((time.perf_counter()-started)*1000,3), error_type=type(exc).__name__, http_status=getattr(exc,'code',None))
            raise
    def run(self, role, context, output_type, *args, **kwargs):
        current=ACTIVE.get();token=ROLE.set(role)
        trace=kwargs.setdefault('trace',[])
        if trace is None:trace=[];kwargs['trace']=trace
        started=time.perf_counter()
        if current:current.emit('role.start', output_schema=output_type.__name__)
        try:
            result=original_run(self,role,context,output_type,*args,**kwargs)
            if current:current.emit('role.end', duration_ms=round((time.perf_counter()-started)*1000,3))
            return result
        except Exception as exc:
            if current:current.emit('role.error', error_type=type(exc).__name__)
            raise
        finally:
            if current:
                for text in trace:
                    if 'output_schema_error' in text:current.emit('output.schema_error')
            ROLE.reset(token)
    def spec(self,name):
        current=ACTIVE.get()
        if current:current.tool_names[id(self)]=name
        return original_spec(self,name)
    def call(self,arguments):
        current=ACTIVE.get(); name=current.tool_names.get(id(self),'unknown') if current else ''
        if current:current.emit('tool.start',name=name,arguments=arguments)
        started=time.perf_counter()
        try:
            result=original_call(self,arguments)
            if current:current.emit('tool.end',name=name,duration_ms=round((time.perf_counter()-started)*1000,3),
                                    status=result.get('status','ok') if isinstance(result,dict) else 'ok',
                                    evidence_ids=[str(result[k]) for k in ('id','source_message_id') if isinstance(result,dict) and result.get(k)])
            return result
        except Exception as exc:
            if current:current.emit('tool.error',name=name,error_type=type(exc).__name__)
            raise
    with ExitStack() as stack:
        for target,attribute,replacement in [(deepseek,'urlopen',request_open),(deepseek.DeepSeekRunner,'run',run),
                                             (ToolBinding,'spec',spec),(ToolBinding,'call',call),(Pregel,'invoke',invoke)]:
            stack.enter_context(patch.object(target,attribute,replacement))
        yield


@contextmanager
def fixed_clock(reference):
    moment=datetime.fromisoformat(reference)
    class FixedDateTime(datetime):
        @classmethod
        def now(cls,tz=None):return moment.astimezone(tz) if tz else moment.replace(tzinfo=None)
        @classmethod
        def utcnow(cls):
            from datetime import timezone
            return moment.astimezone(timezone.utc).replace(tzinfo=None)
    class FixedDate(date):
        @classmethod
        def today(cls):return moment.date()
    with ExitStack() as stack:
        for name,module in list(sys.modules.items()):
            if not name.startswith('app.') or module is None:continue
            if getattr(module,'datetime',None) is datetime:stack.enter_context(patch.object(module,'datetime',FixedDateTime))
            if getattr(module,'date',None) is date:stack.enter_context(patch.object(module,'date',FixedDate))
        yield
