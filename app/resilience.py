"""依赖控制：分类、有限重试、共享熔断与并发隔离。无用户资料和原始URL。"""
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import hashlib
import math
import random
import sqlite3
import threading
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from email.utils import parsedate_to_datetime

from app.config import PROJECT_ROOT, settings
from app.execution import ExecutionStopped, bounded_call, check, emit, scope, remaining


class DependencyFailure(RuntimeError):
    def __init__(self, code, *, dependency='', retryable=False, count_for_circuit=False,
                 retry_after=0, http_status=None):
        self.code, self.dependency, self.retryable = code, dependency, retryable
        self.count_for_circuit, self.retry_after, self.http_status = count_for_circuit, retry_after, http_status
        super().__init__('依赖调用未完成（' + code + '）。')

    def details(self):
        return {'code':self.code, 'dependency':self.dependency, 'retryable':self.retryable,
                'http_status':self.http_status}


def classify(error, dependency=''):
    if isinstance(error, DependencyFailure):
        return error
    if isinstance(error, HTTPError):
        status = error.code
        retry_after = 0
        raw = error.headers.get('Retry-After', '') if error.headers else ''
        try:
            retry_after = max(0, float(raw))
        except (ValueError, TypeError):
            try:
                retry_after = max(0, (parsedate_to_datetime(raw)-datetime.now(timezone.utc)).total_seconds())
            except (ValueError, TypeError, OverflowError):
                pass
        if not math.isfinite(retry_after):retry_after=0
        return DependencyFailure('RATE_LIMITED' if status==429 else 'AUTH_CONFIGURATION' if status in (401,403)
                                 else 'DEPENDENCY_HTTP_ERROR', dependency=dependency,
                                 retryable=status in (408,429,500,502,503,504),
                                 count_for_circuit=status in (408,500,502,503,504),
                                 retry_after=retry_after, http_status=status)
    if isinstance(error, (TimeoutError, URLError, ConnectionError)):
        return DependencyFailure('DEPENDENCY_TIMEOUT' if isinstance(error, TimeoutError) else 'DEPENDENCY_CONNECTION',
                                 dependency=dependency, retryable=True, count_for_circuit=True)
    return DependencyFailure('DEPENDENCY_PROTOCOL' if isinstance(error,(ValueError,KeyError,IndexError,TypeError))
                             else 'DEPENDENCY_FAILED', dependency=dependency)


class CircuitStore:
    """SQLite仅保存依赖标识和健康状态；MCP重建进程不丢熔断状态。"""
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.execute('CREATE TABLE IF NOT EXISTS circuits (key TEXT PRIMARY KEY, failures INTEGER NOT NULL, '
                       'open_until REAL NOT NULL, probe_until REAL NOT NULL, throttle_until REAL NOT NULL)')

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=max(0.001, remaining(1)))
        try:
            with db:
                yield db
        finally:
            db.close()

    def admit(self, key, now):
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('INSERT OR IGNORE INTO circuits VALUES (?,0,0,0,0)',(key,))
            failures, opened, probe, throttled = db.execute('SELECT failures,open_until,probe_until,throttle_until FROM circuits WHERE key=?',(key,)).fetchone()
            if throttled > now:
                raise DependencyFailure('RATE_LIMITED', dependency=key, retry_after=throttled-now)
            if opened > now or probe > now:
                raise DependencyFailure('CIRCUIT_OPEN', dependency=key)
            if opened:
                db.execute('UPDATE circuits SET probe_until=? WHERE key=?',(now+remaining(settings.dependency_timeout_seconds)+1,key))
                emit('circuit.half_open', dependency=key)
            return opened

    def success(self,key,permit=None,now=None):
        with self.connection() as db:
            values=(now if now is not None else time.time(),key)
            if permit is not None:values+= (permit,)
            db.execute('UPDATE circuits SET failures=0,open_until=0,probe_until=0,throttle_until=CASE WHEN throttle_until<=? THEN 0 ELSE throttle_until END WHERE key=?'+
                       (' AND open_until=?' if permit is not None else ''),values)

    def failure(self,key,error,now,permit=None):
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('INSERT OR IGNORE INTO circuits VALUES (?,0,0,0,0)',(key,))
            if permit is not None and db.execute('SELECT open_until FROM circuits WHERE key=?',(key,)).fetchone()[0]!=permit:return
            if error.code=='RATE_LIMITED':
                db.execute('UPDATE circuits SET probe_until=0,throttle_until=? WHERE key=?',(now+max(1,error.retry_after),key))
            elif error.count_for_circuit:
                count = db.execute('SELECT failures FROM circuits WHERE key=?',(key,)).fetchone()[0]+1
                opened = now+settings.circuit_cooldown_seconds if count>=settings.circuit_failure_threshold else 0
                db.execute('UPDATE circuits SET failures=?,open_until=?,probe_until=0 WHERE key=?',(count,opened,key))
                if opened:
                    emit('circuit.open', dependency=key, failures=count)
            else:
                db.execute('UPDATE circuits SET probe_until=0 WHERE key=?',(key,))


CONTROLLER = ContextVar('simon_dependency_controller', default=None)
MODEL_METER = ContextVar('simon_model_attempt_meter', default=None)
_DEFAULT = None
_DEFAULT_LOCK = threading.Lock()


def controller():
    value = CONTROLLER.get()
    if value is not None:
        return value
    global _DEFAULT
    with _DEFAULT_LOCK:
        if _DEFAULT is None:
            _DEFAULT = Controller(CircuitStore(settings.dependency_health_db))
        return _DEFAULT


class Controller:
    def __init__(self, store, *, clock=time.time, sleep=time.sleep, jitter=random.random):
        self.store, self.clock, self.sleep, self.jitter = store, clock, sleep, jitter

    def call(self, dependency, function, *, timeout=None, attempts=None, meter=None, isolate=True):
        permit_box={}
        try:
            return self._call(dependency,function,timeout=timeout,attempts=attempts,meter=meter,isolate=isolate,permit_box=permit_box)
        except ExecutionStopped as exc:
            if exc.layer not in ('dependency','attempt') or exc.code!='DEADLINE_EXCEEDED':
                raise
            started=permit_box.get('attempt_started',False)
            error = DependencyFailure('DEPENDENCY_TIMEOUT' if started else 'BULKHEAD_FULL', dependency=dependency,
                                      retryable=started,count_for_circuit=started)
            self.store.failure(dependency,error,self.clock(),permit_box.get('permit'))
            raise error from None

    def _call(self, dependency, function, *, timeout=None, attempts=None, meter=None, isolate=True,permit_box=None):
        with scope('dependency', timeout or settings.dependency_timeout_seconds,reserve_seconds=settings.finalization_reserve_seconds):
            permit=self.store.admit(dependency, self.clock())
            permit_box['permit']=permit
            attempts = attempts or settings.dependency_max_attempts
            last = None
            for number in range(attempts):
                check()
                permit_box['attempt_started']=False
                try:
                    with scope('attempt', min(settings.model_attempt_timeout_seconds if dependency.startswith('model:')
                                             else settings.external_attempt_timeout_seconds, remaining())):
                        def perform():
                            check()
                            if meter:meter()
                            check()
                            permit_box['attempt_started']=True
                            emit('dependency.attempt', dependency=dependency, attempt=number+1)
                            return function()
                        queue={'wait_seconds':settings.model_queue_wait_seconds,'max_waiters':settings.model_queue_max_waiters} if dependency.startswith('model:') else {}
                        value = bounded_call(dependency,perform,**queue) if isolate else perform()
                        check()
                    self.store.success(dependency,permit,self.clock())
                    emit('dependency.success', dependency=dependency, attempts=number+1)
                    return value
                except ExecutionStopped as exc:
                    # 父任务/节点到期或取消不能被依赖重试、备用源或熔断吞掉。
                    if exc.layer != 'attempt':
                        raise
                    started=permit_box.get('attempt_started',False)
                    last = DependencyFailure('DEPENDENCY_TIMEOUT' if started else 'BULKHEAD_FULL', dependency=dependency,
                                             retryable=started, count_for_circuit=started)
                except Exception as exc:
                    from app.errors import BudgetExceeded
                    if isinstance(exc, BudgetExceeded):
                        raise
                    last = classify(exc, dependency)
                emit('dependency.error', **last.details(), attempt=number+1)
                if not last.retryable or number+1 >= attempts:
                    break
                delay = max(last.retry_after, settings.retry_base_seconds * 2**number * (1+self.jitter()))
                if delay >= remaining():
                    break
                emit('dependency.backoff', dependency=dependency, seconds=delay)
                # 小步等待，取消/父期限不必等完整退避结束。
                until = self.clock()+delay
                while self.clock()<until:
                    check()
                    self.sleep(min(0.05, until-self.clock(), remaining()))
            self.store.failure(dependency,last,self.clock(),permit)
            raise last from None


def identity(provider, endpoint='', credential=''):
    # 不保存URL和密钥；不同账户/端点分别计数。
    suffix = hashlib.sha256((endpoint+'\0'+credential).encode()).hexdigest()[:16]
    return provider+':'+suffix


@contextmanager
def model_meter(callback):
    token = MODEL_METER.set(callback)
    try:
        yield
    finally:
        MODEL_METER.reset(token)
