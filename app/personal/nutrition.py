"""只把用户提供并可追溯的餐食模板绑定到计划，绝不从餐馆名推算营养。"""
import copy
from datetime import date, datetime
from app.multi_agent.quantification import nutrition_total


def set_meal_times(plan, intent):
    target_date = intent.get('target_date')
    for item in plan.get('meal_schedule', []):
        time = intent.get('meal_times', {}).get(item['meal'])
        if not time or item['date'] != target_date or item.get('event_id'):
            continue
        start = datetime.fromisoformat(item['start_at'])
        duration = datetime.fromisoformat(item['end_at']) - start
        hour, minute = map(int, time.split(':'))
        start = start.replace(hour=hour, minute=minute)
        item.update(start_at=start.isoformat(), end_at=(start + duration).isoformat(), assumed=False)
    return plan


def bind_meals(plan, choices, templates, *, target_date=''):
    lookup={t['id']:t for t in templates};warnings=[]
    bound = set()
    for choice in choices:
        template=lookup.get(choice.get('template_id'))
        if not template:warnings.append('忽略不存在的餐食模板ID。');continue
        servings=choice.get('servings',1)
        weekday=choice.get('weekday')
        choice_date = choice.get('date') or target_date
        if target_date and choice_date != target_date:
            warnings.append('忽略单日规划范围以外的餐食选择。')
            continue
        if type(servings) not in (int,float) or not 0.25<=servings<=3 or (not choice_date and weekday not in range(7)):
            warnings.append('忽略无效份数或星期。');continue
        for meal in plan.get('meal_schedule',[]):
            if meal.get('execution_status') in ('completed','partial','skipped'):continue
            if meal['meal'] != choice.get('meal'):continue
            if (meal['date'] != choice_date if choice_date else date.fromisoformat(meal['date']).weekday() != weekday):continue
            if meal.get('event_id'):continue
            slot = (meal['date'], meal['meal'])
            if slot in bound:
                warnings.append('同一日期和餐次只绑定一个主选，重复选项已忽略。')
                continue
            bound.add(slot)
            items=copy.deepcopy(template['items'])
            for item in items:item['grams']*=servings
            meal.update(template_id=template['id'],template_revision=template['revision'],servings=servings,
                        nutrition=nutrition_total(items),title=template['name'],
                        basis='计划分量与用户提供标签的计算，尚未实际摄入。')
    plan['nutrition_warnings']=list(dict.fromkeys(warnings))
    return plan
