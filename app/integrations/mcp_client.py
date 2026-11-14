"""固定本地 MCP 服务的只读白名单客户端；第一阶段按批次建立会话。"""
import asyncio
import json
import os
import sys
import copy
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from app.config import PROJECT_ROOT,settings
from app.execution import ExecutionStopped,bounded_call,check,remaining,scope,utc_deadline,task_execution
from app.resilience import classify,controller,DependencyFailure

ALLOWED = frozenset({'weather', 'venues', 'search', 'ingredients', 'outing', 'restaurants'})
MAX_BATCH_SIZE = 4


async def _batch(requests,progress=None):
    # 保留运行时必要环境，不向工具子进程传递模型 Key 等无关密钥。
    env = {k: v for k, v in os.environ.items() if k.upper() in
           {'PATH', 'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'USERPROFILE', 'PYTHONIOENCODING', 'TAVILY_API_KEY', 'AMAP_API_KEY','SIMON_RESILIENCE_DB'}}
    env['SIMON_MCP_DEADLINE_AT']=utc_deadline(remaining(settings.mcp_batch_timeout_seconds))
    env['SIMON_RESILIENCE_DB']=str(controller().store.path)
    params = StdioServerParameters(command=sys.executable, args=['-m', 'app.integrations.mcp_server'],
                                   cwd=str(PROJECT_ROOT), env=env)
    results=progress if progress is not None else []
    try:
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await asyncio.wait_for(session.initialize(),timeout=remaining(10))
                catalog = await asyncio.wait_for(session.list_tools(),timeout=remaining(10))
                available = {tool.name for tool in catalog.tools} & ALLOWED
                for item in requests:
                    check()
                    name = item['name']
                    if name not in available:
                        results.append({'tool': name, 'status': 'unavailable','code':'TOOL_NOT_REGISTERED', 'message': '工具未注册。'})
                        continue
                    try:
                        response = await asyncio.wait_for(session.call_tool(name, arguments=item['arguments']),
                                                          timeout=remaining(settings.tool_timeout_seconds))
                        check()
                        chunks = [c.text for c in response.content if getattr(c, 'type', None) == 'text']
                        body = json.loads('\n'.join(chunks))
                        if not isinstance(body, dict) or response.isError:
                            raise ValueError('invalid tool response')
                        results.append({**body,'tool':name})
                    except ExecutionStopped:
                        raise
                    except Exception as exc:
                        failure=classify(exc,'mcp:'+name)
                        results.append({'tool':name,'status':'unavailable',**failure.details(),
                                        'message':'本工具未完成，其他成功结果仍保留。'})
    except ExecutionStopped:
        raise
    except Exception:
        results += [{'tool':item['name'],'status':'unavailable','code':'MCP_SESSION_FAILED',
                     'message':'MCP会话未完成，已成功的结果仍保留。'} for item in requests[len(results):]]
    return results


@task_execution
def call_tools(requests):
    # 先过滤，再创建MCP子进程；拒绝项保留原位置，不静默丢掉超额请求。
    if not isinstance(requests, list):
        return [{'tool': 'unknown_tool', 'status': 'invalid_arguments', 'code': 'INVALID_BATCH',
                 'message': 'MCP请求必须是列表。'}]
    results, accepted, positions = [], [], []
    for index, item in enumerate(requests):
        name = item.get('name') if isinstance(item, dict) else None
        label = name if isinstance(name, str) and name in ALLOWED else 'unknown_tool'
        if index >= MAX_BATCH_SIZE:
            result = {'tool': label, 'status': 'limit_reached', 'code': 'BATCH_LIMIT_REACHED',
                      'message': '单批最多调用4个MCP工具。'}
        elif label == 'unknown_tool':
            result = {'tool': label, 'status': 'denied', 'code': 'TOOL_NOT_ALLOWED',
                      'message': 'MCP工具不在只读白名单中。'}
        elif not isinstance(item.get('arguments'), dict):
            result = {'tool': label, 'status': 'invalid_arguments', 'code': 'INVALID_ARGUMENT_OBJECT',
                      'message': 'MCP工具参数必须是对象。'}
        else:
            positions.append(index)
            accepted.append({'name': name, 'arguments': item['arguments']})
            result = None
        results.append(result)
    if accepted:
        progress=[]
        try:
            with scope('tool-batch',min(settings.mcp_batch_timeout_seconds,settings.tool_timeout_seconds*len(accepted)),reserve_seconds=settings.finalization_reserve_seconds):
                responses = bounded_call('mcp-session',lambda:asyncio.run(_batch(accepted,progress)))
        except ExecutionStopped as exc:
            if exc.layer!='tool-batch':raise
            responses=copy.deepcopy(progress)
            responses += [{'tool':item['name'],'status':'unavailable','code':'TOOL_BATCH_TIMEOUT',
                           'message':'环境查询超过本次时间预算。'} for item in accepted[len(responses):]]
        except DependencyFailure as exc:
            responses=[{'tool':item['name'],'status':'unavailable',**exc.details(),
                        'message':'本次工具查询未获执行名额。'} for item in accepted]
        except Exception:
            responses = [{'tool': item['name'], 'status': 'unavailable',
                          'message': 'MCP 会话失败或超时。'} for item in accepted]
        for offset,index in enumerate(positions):
            results[index] = responses[offset] if offset<len(responses) else {'tool':accepted[offset]['name'],
                'status':'unavailable','code':'MCP_INCOMPLETE_RESPONSE','message':'工具未返回对应结果。'}
    return results
