"""可安全返回给界面的业务错误；不包含密钥或服务商原始响应。"""
from datetime import datetime,timedelta
from zoneinfo import ZoneInfo
import re


class ToolConfigurationError(RuntimeError):
    """可信代码装配工具出错；在发起模型请求前停止。"""


class ToolCallError(Exception):
    """可反馈给模型的结构化错误，不携带底层异常正文。"""
    def __init__(self,code,message,*,stage='execution',status='tool_error',retryable=False,**details):
        self.result={'status':status,'code':code,'stage':stage,'message':message,'retryable':retryable,**details}
        super().__init__(message)


class ToolArgumentError(ToolCallError):
    @classmethod
    def from_validation(cls,error,*,output=False):
        issues=[]
        for item in error.errors(include_input=False,include_url=False,include_context=False)[:8]:
            parts=[str(part) for part in item['loc']]
            field='.'.join(part if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,63}|[0-9]{1,6}',part) else '<field>' for part in parts)
            kind=item['type']
            message={'extra_forbidden':'该字段不受支持，请删除。','missing':'缺少必填字段。',
                     'literal_error':'取值不在允许的枚举中。','enum':'取值不在允许的枚举中。'}.get(kind,'字段类型或取值不符合Schema。')
            issues.append({'field':field,'type':kind,'message':message})
        kinds={item['type'] for item in issues}
        code=('OUTPUT_SCHEMA_INVALID' if output else 'UNSUPPORTED_ARGUMENT' if 'extra_forbidden' in kinds
              else 'MISSING_ARGUMENT' if 'missing' in kinds else 'INVALID_ARGUMENT_VALUE')
        details={'details':issues}
        if len(issues)==1:details['field']=issues[0]['field']
        return cls(code,'提交结果不符合输出Schema。' if output else '工具参数未通过Schema校验，请按字段提示修正。',
                   stage='output' if output else 'schema',status='invalid_output' if output else 'invalid_arguments',**details)


class BudgetExceeded(RuntimeError):
    def __init__(self,kind,used,limit,day,timezone_name):
        self.kind,self.used,self.limit,self.day=kind,used,limit,day
        self.reset_at=(datetime.fromisoformat(day)+timedelta(days=1)).replace(tzinfo=ZoneInfo(timezone_name)).isoformat()
        label='模型请求' if kind=='model' else '外部查询'
        super().__init__(f'今日{label}已使用{used}/{limit}次，达到本项目设置的每日上限。可在“我的 → 自动调整与联网授权”调整上限，或等待次日恢复；这不表示DeepSeek账户余额不足。')

    def details(self):
        return {'code':'daily_budget_exceeded','kind':self.kind,'used':self.used,'limit':self.limit,
                'remaining':max(0,self.limit-self.used),'day':self.day,'reset_at':self.reset_at}
