"""节点边界：模型角色有自己的预算，领域失败可交给汇合节点决策。"""
from app.config import settings
from app.execution import ExecutionStopped,bounded_call,scope
from app.resilience import DependencyFailure
from app.multi_agent.context_builder import ContextBudgetError


def invoke_role(runner,role,*args,**kwargs):
    with scope('node:'+role,settings.role_timeout_seconds,reserve_seconds=settings.finalization_reserve_seconds):
        return bounded_call('graph-node',lambda:runner.run(role,*args,**kwargs),limit=8)


def role_failure(role,error):
    if isinstance(error,ExecutionStopped) and (error.code!='DEADLINE_EXCEEDED' or not error.layer.startswith(('role:','node:'))):
        raise error
    if not isinstance(error,(ExecutionStopped,DependencyFailure,ContextBudgetError)):
        raise error
    return {'role':role,'code':getattr(error,'code','CONTEXT_BUDGET'),
            'layer':getattr(error,'layer','node:'+role),'retryable':bool(getattr(error,'retryable',False))}
