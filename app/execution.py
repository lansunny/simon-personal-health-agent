"""执行期限和取消信号是运行时能力，不进入LangGraph State或模型上下文。"""
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import wraps
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
import threading
import time

from app.config import settings


class ExecutionStopped(RuntimeError):
    def __init__(self, code, layer='task'):
        self.code, self.layer = code, layer
        self.retryable = False
        super().__init__({'DEADLINE_EXCEEDED':'执行时间预算已用完。',
                          'CANCELLED':'任务已取消。', 'SUPERSEDED':'执行所有权已失效。'}.get(code, '执行已停止。'))

    def details(self):
        return {'code':self.code, 'layer':self.layer, 'retryable':False}


CURRENT = ContextVar('simon_execution', default=None)
EVENT_SINK = ContextVar('simon_execution_events', default=None)


def emit(event, **fields):
    sink = EVENT_SINK.get()
    if sink is not None:
        sink.append({'event':event, **fields})


@dataclass
class Scope:
    layer: str
    deadline: float
    parent: object = None
    guard: object = None
    clock: object = time.monotonic
    cancelled: threading.Event = field(default_factory=threading.Event)

    def check(self, db=None):
        if self.parent:
            self.parent.check(db)
        if self.clock() >= self.deadline:
            raise ExecutionStopped('DEADLINE_EXCEEDED', self.layer)
        if self.cancelled.is_set():
            raise ExecutionStopped('CANCELLED', self.layer)
        if self.guard:
            self.guard(db)

    def remaining(self):
        self.check()
        own = max(0, self.deadline - self.clock())
        return min(own, self.parent.remaining()) if self.parent else own


@contextmanager
def scope(layer, seconds, *, guard=None, clock=None, reserve_seconds=0):
    parent = CURRENT.get()
    clock = clock or (parent.clock if parent else time.monotonic)
    allocation=max(0,seconds)
    if parent and reserve_seconds:
        parent_left=parent.remaining()
        reserve=min(reserve_seconds,parent_left*0.1)
        allocation=min(allocation,max(0,parent_left-reserve))
    value = Scope(layer, clock() + allocation, parent, guard, clock)
    token = CURRENT.set(value)
    emit('scope.start', layer=layer, budget_seconds=allocation,requested_seconds=max(0,seconds))
    try:
        value.check()
        yield value
        value.check()
    except ExecutionStopped as exc:
        emit('scope.stopped', **exc.details())
        raise
    finally:
        value.cancelled.set()
        CURRENT.reset(token)


@contextmanager
def detached():
    """仅用于记录终态/续租等控制面写入；业务提交不得使用。"""
    token = CURRENT.set(None)
    try:
        yield
    finally:
        CURRENT.reset(token)


def check(db=None):
    value = CURRENT.get()
    if value:
        value.check(db)


def current_job_id():
    value=CURRENT.get()
    while value:
        if value.guard and getattr(value.guard,'job_id',None):return value.guard.job_id
        value=value.parent
    return None


def remaining(default=30):
    value = CURRENT.get()
    return min(default, value.remaining()) if value else default


def utc_deadline(seconds):
    return datetime.fromtimestamp(time.time() + seconds, timezone.utc).isoformat()


def task_execution(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        if CURRENT.get() is not None:
            check()
            return function(*args, **kwargs)
        with scope('task', settings.task_timeout_seconds):
            return bounded_call('interactive-task',lambda:function(*args, **kwargs),limit=8)
    return wrapped


# 名额在实际工作结束时释放。等待超时不能把仍在运行的线程当作已经停止。
_POOLS = {}
_QUEUES = {}
_LOCK = threading.Lock()


def bounded_call(name, function, *, limit=None, wait_seconds=0, max_waiters=0):
    limit = limit or settings.dependency_max_inflight
    key = (name, limit)
    with _LOCK:
        if key not in _POOLS:
            _POOLS[key] = (ThreadPoolExecutor(max_workers=limit, thread_name_prefix='simon-bound'),
                           threading.BoundedSemaphore(limit))
        pool, slots = _POOLS[key]
    check()
    acquired=slots.acquire(blocking=False)
    if not acquired:
        from app.resilience import DependencyFailure
        if wait_seconds<=0 or max_waiters<=0:
            raise DependencyFailure('BULKHEAD_FULL', dependency=name, retryable=False, count_for_circuit=False)
        with _LOCK:
            queue_key=(key,max_waiters)
            if queue_key not in _QUEUES:_QUEUES[queue_key]=threading.BoundedSemaphore(max_waiters)
            queue=_QUEUES[queue_key]
        if not queue.acquire(blocking=False):
            raise DependencyFailure('BULKHEAD_FULL',dependency=name,count_for_circuit=False)
        started=time.monotonic()
        emit('bulkhead.wait',dependency=name)
        try:
            while not acquired:
                check()
                left=wait_seconds-(time.monotonic()-started)
                if left<=0:raise DependencyFailure('BULKHEAD_FULL',dependency=name,count_for_circuit=False)
                acquired=slots.acquire(timeout=min(0.05,left,remaining(0.05)))
            emit('bulkhead.admitted',dependency=name,wait_seconds=round(time.monotonic()-started,4))
        finally:
            queue.release()
    try:check()
    except BaseException:
        slots.release()
        raise
    context = copy_context()
    def work():
        try:
            return context.run(function)
        finally:
            # 先释放实际执行名额，再让Future对调用方可见为完成，避免健康串行调用被误拒绝。
            slots.release()
    try:
        future = pool.submit(work)
    except BaseException:
        slots.release()
        raise
    while True:
        try:
            result = future.result(timeout=min(0.05, remaining(0.05)))
            check()
            return result
        except FutureTimeout:
            # FutureTimeout也可能是工作函数主动抛出的TimeoutError。
            if future.done():
                return future.result()
            check()
