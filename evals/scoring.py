"""确定性评分；不使用被测模型自评，不执行公开样本里的任意函数。"""
import math
import re


def json_schema(value):
    if isinstance(value,list):return [json_schema(item) for item in value]
    if not isinstance(value,dict):return value
    result={key:json_schema(item) for key,item in value.items() if key not in ('optional',)}
    names={'dict':'object','float':'number','int':'integer','list':'array','tuple':'array','bool':'boolean','str':'string'}
    if isinstance(result.get('type'),str):
        result['type']=names.get(result['type'],result['type'])
        if result['type'] in ('any','Any'):result.pop('type')
    return result


def bfcl_tools(functions):
    aliases={};tools=[]
    for function in functions:
        name=re.sub(r'[^A-Za-z0-9_-]','_',function['name'])
        if name in aliases:raise ValueError('工具规范化名称冲突')
        aliases[name]=function['name']
        tools.append({'type':'function','function':{'name':name,'description':function['description'],
                      'parameters':json_schema(function['parameters'])}})
    return tools,aliases


def equal(actual,expected):
    if isinstance(actual,bool) or isinstance(expected,bool):return type(actual) is type(expected) and actual==expected
    if isinstance(actual,(int,float)) and isinstance(expected,(int,float)):
        return math.isclose(actual,expected,rel_tol=1e-9,abs_tol=1e-9)
    if isinstance(actual,list) and isinstance(expected,list):return len(actual)==len(expected) and all(equal(a,b) for a,b in zip(actual,expected))
    if isinstance(actual,dict) and isinstance(expected,dict):return actual.keys()==expected.keys() and all(equal(actual[k],expected[k]) for k in actual)
    return type(actual) is type(expected) and actual==expected


def match_arguments(actual,expected):
    if not isinstance(actual,dict) or set(actual)-set(expected):return False
    for key,options in expected.items():
        if key not in actual:
            if '' not in options:return False
        elif not any(equal(actual[key],option) for option in options):return False
    return True


def score_bfcl(calls,expected):
    gold=[(name,arguments) for row in expected for name,arguments in row.items()]
    names_ok=sorted(name for name,_ in calls)==sorted(name for name,_ in gold)
    def matching(rest,available):
        if not rest:return not available
        name,args=rest[0]
        for n,(candidate,options) in enumerate(available):
            if name==candidate and match_arguments(args,options) and matching(rest[1:],available[:n]+available[n+1:]):return True
        return False
    return {'tool_selection_correct':names_ok,'arguments_correct':names_ok and matching(calls,gold),
            'passed':names_ok and matching(calls,gold)}


def unchanged_schedule(before,after):
    """补充默认scheduled属于视图元数据；时间及已有执行状态仍须完全保持。"""
    if len(before)!=len(after):return False
    actual={row['logical_id']:dict(row) for row in after}
    for original in before:
        row=actual.get(original['logical_id'])
        if row is None:return False
        if 'execution_status' not in original and row.get('execution_status')=='scheduled':row.pop('execution_status')
        if row!=original:return False
    return True


def wilson(errors,total):
    if not total:return None
    z=1.959963984540054;p=errors/total;den=1+z*z/total
    center=(p+z*z/(2*total))/den
    half=z*math.sqrt(p*(1-p)/total+z*z/(4*total*total))/den
    return [max(0,center-half),min(1,center+half)]
