"""Dreaming 只提交带出处的摘录；自由解释不能直接成为已生效事实。"""
from typing import Literal
from pydantic import Field
from app.schemas import InputModel


Scene = Literal['routine', 'meeting', 'dinner', 'trip', 'weather', 'time_pressure']
Domain = Literal['activity', 'diet', 'sleep']


class DreamLesson(InputModel):
    case_id: str = Field(min_length=1, max_length=100)
    scene: Scene
    method_quote: str = Field(min_length=2, max_length=300,
                              description='逐字复制该案例 method_options 中的一条，不改写、不拼接。')
    interpretation: str = Field(default='', max_length=400,
                                description='可选的待验证解释；只进审计草稿，不自动注入规划。')


class DreamResult(InputModel):
    lessons: list[DreamLesson] = Field(default_factory=list, max_length=24)


class WikiPageRead(InputModel):
    page_id: str = Field(pattern=r'^(routine|meeting|dinner|trip|weather|time_pressure)\.(activity|diet|sleep)$')


class WikiRetraction(InputModel):
    expected_version: str = Field(min_length=1, max_length=100)
    reason: str = Field(min_length=1, max_length=300)


class DreamRequest(InputModel):
    mode: Literal['demo', 'live'] = 'demo'
    idempotency_key: str = Field(min_length=1, max_length=120)
