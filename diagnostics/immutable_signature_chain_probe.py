"""Immutable vs mutable pre-bound signatures inside a chain -- local diagnostic.

Why this exists
---------------
In Celery canvas a pre-bound signature can either consume the return value of
the previous chain node (``s()`` / ``immutable=False``) or ignore it and keep
its own pre-bound arguments (``si()`` / ``immutable=True``).  The behaviour is
decided in three different places depending on how the canvas is executed:

* ``Signature._merge``          (celery/canvas.py:556-596)  -- the immutable
  short-circuit that keeps ``self.args``/``self.kwargs``.
* ``_chain.prepare_steps``      (celery/canvas.py:1434-1445) -- worker path,
  the *first* task gets the partial args via ``task.clone(args, kwargs)``;
  every later task is cloned with no arguments at all.
* ``_chain.apply``              (celery/canvas.py:1537-1578) -- eager path,
  ``last.get()`` is passed as the first positional arg of every following
  node, no matter what.

This script records what the downstream task *actually receives* (positional
args, keyword args and execution options) for

    - direct execution of the prototype,
    - execution as the tail of a chain,
    - the same two, after the signature was serialized and rebuilt from data,

and it records *how many times* each node ran -- the final return value alone
cannot distinguish "consumed the parent value" from "left it on the chain".

It then adds three things that the return value never shows:

    - option precedence (eager direct vs eager chain vs the worker message),
    - serialization fidelity (what survives a JSON round-trip, what does not),
    - a failure with an errback: which nodes ran, what the errback received,
      and whether the same prototype is polluted afterwards.

Everything runs in-process: ``broker='memory://'``,
``backend='cache+memory://'``.  Nothing is sent anywhere.  The script wraps
``Task.apply``, ``Backend._errback_arity_greater`` and two loggers to record
what happened; those wrappers exist only inside this process.

Usage
-----
    python diagnostics/immutable_signature_chain_probe.py
    python diagnostics/immutable_signature_chain_probe.py --verbose
    python diagnostics/immutable_signature_chain_probe.py --embedded-worker
"""
from __future__ import annotations

import argparse
import logging
import sys
from collections import Counter

from kombu.utils.functional import maybe_list
from kombu.utils.json import dumps, loads

from celery import Celery, chain, signature
from celery.app.task import Context, Task as BaseTask
from celery.backends.base import Backend


# --------------------------------------------------------------------------
# recording harness
# --------------------------------------------------------------------------
RECORDS: list[dict] = []
LOGS: list[dict] = []
STATE = {'branch': '<none>'}
COUNTS: Counter = Counter()


def record(kind, **fields):
    RECORDS.append({'branch': STATE['branch'], 'kind': kind, **fields})


class _BackendLogCapture(logging.Handler):
    """Capture the two loggers that report errback problems."""

    def emit(self, record_):                   # noqa: A003 - logging API
        exc = record_.exc_info[1] if record_.exc_info else None
        LOGS.append({'branch': STATE['branch'], 'logger': record_.name,
                     'level': record_.levelname, 'message': record_.getMessage(),
                     'exc': '%s: %s' % (type(exc).__name__, exc) if exc else None})


for _logger_name in ('celery.backends.base', 'celery.app.trace'):
    _logger = logging.getLogger(_logger_name)
    _logger.handlers[:] = [_BackendLogCapture()]
    _logger.setLevel(logging.DEBUG)
    _logger.propagate = False


# Watch the errback classifier itself so every reported row can be tied to the
# exact branch that celery/backends/base.py:377-389 took.
_ORIGINAL_ARITY = Backend._errback_arity_greater


def _traced_arity(self, errback, n):
    decision = _ORIGINAL_ARITY(self, errback, n)
    record('errback-classify', task=errback.task, immutable=bool(errback.immutable),
           stored_args=norm(tuple(errback.args or ())),
           stored_kwargs=norm(dict(errback.kwargs or {})),
           arity_greater_than_1=bool(decision))
    return decision


Backend._errback_arity_greater = _traced_arity


def brief(value, limit=90):
    """Stable short repr for report cells (signatures, tasks, ...)."""
    if isinstance(value, dict) and 'task' in value:
        return '<sig %s args=%s kwargs=%s imm=%s>' % (
            value['task'], list(value.get('args') or ()), dict(value.get('kwargs') or {}),
            value.get('immutable'))
    text = repr(value)
    return text if len(text) <= limit else text[:limit - 3] + '...'


def norm(value):
    """Turn whatever the dispatcher passed into a JSON-ish comparison form."""
    if isinstance(value, tuple):
        return tuple(norm(v) for v in value)
    if isinstance(value, list):
        return [norm(v) for v in value]
    if isinstance(value, dict):
        return {k: norm(v) for k, v in value.items()}
    return value


_ORIGINAL_APPLY = BaseTask.apply


def _traced_apply(self, args=None, kwargs=None, **options):
    record(
        'dispatch',
        task=self.name,
        args=norm(tuple(args or ())),
        kwargs=norm(dict(kwargs or {})),
        options={key: options.get(key) for key in
                 ('queue', 'routing_key', 'exchange', 'priority', 'task_id', 'link', 'link_error')},
    )
    return _ORIGINAL_APPLY(self, args, kwargs, **options)


BaseTask.apply = _traced_apply


# --------------------------------------------------------------------------
# app + tasks
# --------------------------------------------------------------------------
def build_app(name='diag'):
    app = Celery(name, broker='memory://', backend='cache+memory://')
    app.conf.update(
        task_always_eager=True,          # "直接 eager 执行"
        task_eager_propagates=False,
        task_store_eager_result=True,
        task_serializer='json',
        result_extended=True,
        worker_hijack_root_logger=False,
    )
    return app


app = build_app()

TASKS = {}


def define_tasks(app):
    @app.task(name='diag.source')
    def source(**kwargs):
        """Returns 7 -- the value every downstream node may or may not get."""
        record('body', task='diag.source', args=(), kwargs=norm(dict(kwargs)),
               options={}, delivery={}, task_id=None, parent_id=None)
        return 7

    @app.task(name='diag.sink')
    def sink(*args, **kwargs):
        """The downstream prototype: records exactly what it was called with."""
        request = sink.request
        delivery = dict(request.delivery_info or {})
        record('body', task='diag.sink', args=norm(args), kwargs=norm(kwargs),
               options={'routing_key': delivery.get('routing_key'),
                        'exchange': delivery.get('exchange'),
                        'priority': delivery.get('priority')},
               delivery=delivery, task_id=request.id, parent_id=request.parent_id)
        return {'args': norm(args), 'kwargs': norm(kwargs)}

    @app.task(name='diag.middle')
    def middle(*args, **kwargs):
        record('body', task='diag.middle', args=norm(args), kwargs=norm(kwargs),
               options={}, delivery={}, task_id=middle.request.id,
               parent_id=middle.request.parent_id)
        return {'middle-saw': norm(args), 'kwargs': norm(kwargs)}

    @app.task(name='diag.boom')
    def boom(*args, **kwargs):
        record('body', task='diag.boom', args=norm(args), kwargs=norm(kwargs),
               options={}, delivery={}, task_id=boom.request.id,
               parent_id=boom.request.parent_id)
        raise ValueError('boom-from-middle-node')

    @app.task(name='diag.err_inline')
    def err_inline(request, exc, traceback):
        """Two-or-more-argument errback: called inline, no task message."""
        record('body', task='diag.err_inline', args=(brief(request, 40), type(exc).__name__),
               kwargs={}, options={}, delivery={},
               task_id=None, parent_id=None,
               errback_args=norm(tuple(getattr(request, 'args', ()) or ())),
               errback_kwargs=norm(dict(getattr(request, 'kwargs', {}) or {})),
               errback_chain=list(request.get('chain') or []))
        return 'err_inline'

    @app.task(name='diag.err_task')
    def err_task(task_id):
        """One-argument errback: re-dispatched as a real task with the failed id."""
        record('body', task='diag.err_task', args=(task_id,), kwargs={}, options={},
               delivery={}, task_id=err_task.request.id, parent_id=err_task.request.parent_id)
        return 'err_task'

    @app.task(name='diag.err_pair')
    def err_pair(a, b):
        record('body', task='diag.err_pair', args=(a, b), kwargs={}, options={},
               delivery={}, task_id=err_pair.request.id, parent_id=err_pair.request.parent_id)
        return 'err_pair'

    TASKS.update(source=source, sink=sink, middle=middle, boom=boom,
                 err_inline=err_inline, err_task=err_task, err_pair=err_pair)


define_tasks(app)

# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def proto(immutable, tag='io'):
    """Build m = s(3, tag="io") or i = si(3, tag="io") from one prototype."""
    factory = TASKS['sink'].si if immutable else TASKS['sink'].s
    return factory(3, tag=tag)


def to_payload(sig):
    """Serialize a signature exactly like a task message body would."""
    return loads(dumps(dict(sig)))


def rebuild(payload):
    """Reassemble a signature (or chain) from the deserialized dict."""
    return signature(payload, app=app)


def run(branch, factory):
    """Execute one branch, isolating its records, and return its outcome."""
    STATE['branch'] = branch
    start = len(RECORDS)
    outcome = None
    try:
        result = factory()
        outcome = ('returned', getattr(result, 'state', None),
                   brief(getattr(result, 'result', result), 70))
    except Exception as exc:                      # noqa: BLE001 - diagnostic
        outcome = ('raised', type(exc).__name__, str(exc)[:90])
    for rec in RECORDS[start:]:
        if rec['kind'] == 'body':
            COUNTS[(branch, rec['task'])] += 1
    return outcome


def tally(branch):
    """Recount a branch that was executed outside :func:`run`."""
    for rec in RECORDS:
        if rec['branch'] == branch and rec['kind'] == 'body':
            COUNTS[(branch, rec['task'])] += 1


def summary(branch, downstream='diag.sink'):
    """What the downstream task actually received, and how often it ran."""
    bodies = [r for r in RECORDS if r['branch'] == branch and r['kind'] == 'body'
              and r['task'] == downstream]
    dispatch = [r for r in RECORDS if r['branch'] == branch and r['kind'] == 'dispatch'
                and r['task'] == downstream]
    return {
        'runs': len(bodies),
        'args': bodies[-1]['args'] if bodies else None,
        'kwargs': bodies[-1]['kwargs'] if bodies else None,
        'called_with': (dispatch[-1]['args'], dispatch[-1]['kwargs']) if dispatch else (None, None),
        'options': dispatch[-1]['options'] if dispatch else None,
        'seen_in_request': bodies[-1]['options'] if bodies else None,
        'parent_chain_runs': COUNTS[(branch, 'diag.source')],
    }


def compact(text, limit=52):
    """Shorten noisy exception text for table cells."""
    text = (text or '').replace('define_tasks.<locals>.', '')
    if 'raised unexpected: ' in text:
        text = text.split('raised unexpected: ', 1)[1]
    return text if len(text) <= limit else text[:limit - 3] + '...'


def fmt(value):
    if value is None:
        return '-'
    if isinstance(value, tuple):
        return '(' + ', '.join(fmt(v) for v in value) + (',)' if len(value) == 1 else ')')
    if isinstance(value, list):
        return '[' + ', '.join(fmt(v) for v in value) + ']'
    if isinstance(value, dict):
        return '{' + ', '.join('%s=%s' % (k, fmt(v)) for k, v in value.items()) + '}'
    return repr(value)


def table(headers, rows, widths=None):
    cells = [[str(c) for c in row] for row in rows]
    if widths is None:
        widths = [max([len(headers[i])] + [len(r[i]) for r in cells])
                  for i in range(len(headers))]
    print('  '.join(h.ljust(w) for h, w in zip(headers, widths)))
    print('  '.join('-' * w for w in widths))
    for row in cells:
        print('  '.join(c.ljust(w) for c, w in zip(row, widths)))


def rule(title):
    print()
    print('=' * 100)
    print(title)
    print('=' * 100)

# --------------------------------------------------------------------------
# section 1 -- prototypes
# --------------------------------------------------------------------------
def section_prototypes():
    rule('1. 同一个下游原型派生的两个签名（可变 s / 不可变 si）')
    m, i = proto(False), proto(True)
    table(['原型', 'dict(signature)', 'args', 'kwargs', 'immutable'],
          [['m = s(3, tag="io")', 'sink.s', fmt(m.args), fmt(m.kwargs), str(m.immutable)],
           ['i = si(3, tag="io")', 'sink.si', fmt(i.args), fmt(i.kwargs), str(i.immutable)]])
    print()
    print('两个签名只差 immutable 一位，其余完全相同：')
    print('  m:', dumps(dict(m)))
    print('  i:', dumps(dict(i)))
    return m, i


# --------------------------------------------------------------------------
# section 2 -- what the downstream actually receives
# --------------------------------------------------------------------------
def section_matrix():
    rule('2. 下游实际收到的实参 / 关键字 / 选项（每条都标注分支与执行次数）')
    print('调用方在这四条上各补一次新的 tag 与队列选项：')
    print('  直连:   proto.apply_async((7,), {"tag": "caller"}, queue="caller-q")')
    print('  链尾:   chain(source, proto).apply_async(queue="caller-q")   # 7 由上一节点给')
    print()

    rows = []
    for label, immutable in (('mutable  (s)', False), ('immutable(si)', True)):
        for mode in ('direct', 'chain'):
            for flavour in ('in-memory', 'reassembled'):
                prototype = proto(immutable)
                target = rebuild(to_payload(prototype)) if flavour == 'reassembled' else prototype

                branch = 'S%s/%s/%s' % ('-mut' if not immutable else '-imm', mode,
                                        'mem' if flavour == 'in-memory' else 'data')
                if mode == 'direct':
                    outcome = run(branch, lambda t=target: t.apply_async(
                        (7,), {'tag': 'caller'}, queue='caller-q'))
                else:
                    outcome = run(branch, lambda t=target: chain(
                        TASKS['source'].s(), t).apply_async(queue='caller-q'))

                info = summary(branch)
                rows.append([
                    branch, label, mode, flavour,
                    fmt(info['args']), fmt(info['kwargs']),
                    fmt((info['options'] or {}).get('queue')),
                    ('%s(runs=%d)' % (outcome[0], info['runs'])) if outcome else 'runs=0',
                ])
    table(['分支', '原型', '调用方式', '来源', '下游 args', '下游 kwargs',
           '队列选项', '返回值 / 执行次数'], rows)
    print()
    print('读法：')
    print('  * mutable 分支里 7 出现在下游 args 的首位（(7, 3)），调用方的 tag 覆盖了原型里的 io；')
    print('  * immutable 分支里下游只拿到 (3,)，原型 kwargs 保持 tag=io，调用方 tag 被丢弃；')
    print('    这就是 Signature._merge 的 immutable 短路（celery/canvas.py:592-593）。')
    print('  * 序列化/重建只改变 args 的容器类型（tuple -> list），不改变上面这两条语义；')
    print('    每条分支的下游都只执行 1 次，重放不会让下游多跑。')
    print()
    print('链尾场景里“调用方 tag 传不到下游”是另一件事，单独验证：')
    rows = []
    for label, immutable in (('mutable  (s)', False), ('immutable(si)', True)):
        prototype = proto(immutable)
        branch = 'S%s/chain/tag-to-head' % ('-mut' if not immutable else '-imm')
        outcome = run(branch, lambda p=prototype: chain(
            TASKS['source'].s(), p).apply_async(kwargs={'tag': 'caller'}))
        src_bodies = [r for r in RECORDS if r['branch'] == branch and r['task'] == 'diag.source']
        info = summary(branch)
        rows.append([branch, label, fmt(src_bodies[-1]['kwargs'] if src_bodies else None),
                     fmt(info['args']), fmt(info['kwargs']),
                     '%s(runs=%d)' % (outcome[0], info['runs'])])
    table(['分支', '原型', '头节点 source 收到', '下游 args', '下游 kwargs', '结果/次数'], rows)
    print()
    print('  链级别的 kwargs 只交给第一个节点（_chain.apply 的 fkwargs 只用于首个 task），')
    print('  下游既没拿到 caller tag，也没被它影响 —— 这是“留在链上但不传给下游”的一半。')
    print()

    print('把 s / si 放到链中间（source -> middle -> sink），看“留下的 7 去哪了”：')
    rows = []
    for label, immutable in (('mutable  (s)', False), ('immutable(si)', True)):
        middle_factory = TASKS['middle'].si if immutable else TASKS['middle'].s
        node = middle_factory(30)
        branch = 'S%s/chain/middle' % ('-mut' if not immutable else '-imm')
        outcome = run(branch, lambda n=node: chain(
            TASKS['source'].s(), n, TASKS['sink'].s(9)).apply_async())
        mid_bodies = [r for r in RECORDS if r['branch'] == branch
                      and r['kind'] == 'body' and r['task'] == 'diag.middle']
        info = summary(branch)
        rows.append([branch, label, fmt(mid_bodies[-1]['args'] if mid_bodies else None),
                     fmt(info['args']), '%s(runs=%d)' % (outcome[0], info['runs'])])
    table(['分支', '中间节点原型', '中间节点收到', '链尾 sink 收到', '结果/次数'], rows)
    print('  可变中间节点把 7 吃进自己的 args；不可变中间节点丢掉 7，链尾拿到的只是中间节点的返回值。')
    print('  两种情况下 7 都不会“穿过去”，区别只在于它有没有出现在中间节点的调用里。')


# --------------------------------------------------------------------------
# section 3 -- option precedence, eager vs worker
# --------------------------------------------------------------------------
def publish_capture(chain_sig, **options):
    """Build the exact first task message a worker would consume, no broker."""
    captured = []

    def fake_send_task(name, args=None, kwargs=None, **opts):
        captured.append({'name': name, 'args': norm(tuple(args or ())),
                         'kwargs': norm(dict(kwargs or {})), 'options': dict(opts)})
        return type('FakeResult', (), {'id': opts.get('task_id'), 'state': 'PENDING'})()

    real_send, real_eager = app.send_task, app.conf.task_always_eager
    app.send_task = fake_send_task
    app.conf.task_always_eager = False
    try:
        chain_sig.apply_async(**options)
    finally:
        app.send_task, app.conf.task_always_eager = real_send, real_eager
    message = captured[0]
    message['chain'] = loads(dumps(message['options'].get('chain') or []))
    return message


def section_option_precedence():
    rule('3. 队列选项的优先级：直接 eager / eager 链 / worker 消息 三者不一致')
    rows = []
    for label, immutable in (('mutable  (s)', False), ('immutable(si)', True)):
        prefix = 'S%s' % ('-mut' if not immutable else '-imm')
        baked = proto(immutable).set(queue='baked-q', priority=3)

        branch = prefix + '/opt-direct'
        run(branch, lambda p=baked: p.apply_async((7,), queue='caller-q', priority=9))
        info = summary(branch)
        rows.append([branch, label, 'direct eager', 'baked-q/3 + caller-q/9',
                     fmt((info['options'] or {}).get('queue')),
                     fmt((info['seen_in_request'] or {}).get('priority'))])

        branch = prefix + '/opt-chain'
        run(branch, lambda p=baked: chain(TASKS['source'].s(), p).apply_async(
            queue='chain-q', priority=9))
        info = summary(branch)
        rows.append([branch, label, 'chain eager', 'baked-q/3 + chain-q/9',
                     fmt((info['options'] or {}).get('queue')),
                     fmt((info['seen_in_request'] or {}).get('priority'))])

        message = publish_capture(chain(TASKS['source'].s(), baked), queue='chain-q', priority=9)
        downstream = message['chain'][-1]
        rows.append([prefix + '/opt-wire (未执行)', label, 'worker 消息',
                     'baked-q/3 + chain-q/9',
                     fmt(downstream['options'].get('queue')),
                     fmt(downstream['options'].get('priority'))])
    table(['分支', '原型', '路径', '设置', '下游队列', '下游优先级'], rows)
    print()
    print('  直连 eager：调用方选项覆盖原型（Signature._merge 的 new_options）。')
    print('  eager 链：链级选项覆盖每个节点（_chain.apply 的 task_options 被传给所有 task）。')
    print('  worker 消息：原型自己烘焙的 queue/priority 留在 chain 字段里，链级选项只作用于首个消息。')
    print('  也就是说同一份 canvas 在 eager 与 worker 下会被路由到不同的队列 —— 本地 eager 测试看不出来。')


# --------------------------------------------------------------------------
# section 4 -- serialization fidelity
# --------------------------------------------------------------------------
def section_fidelity():
    rule('4. 序列化保真度：哪些东西能原样回来，哪些会悄悄变')
    prototype = TASKS['sink'].si((1, 2), tag=(3, 4))
    payload = to_payload(prototype)
    rebuilt = rebuild(payload)

    print('原始:', dumps(dict(prototype)))
    table(['字段', '序列化前', '重建后', '结论'], [
        ['args 容器', fmt(prototype.args), fmt(rebuilt.args), 'tuple -> list（JSON 没有 tuple）'],
        ['kwargs 值容器', fmt(prototype.kwargs), fmt(rebuilt.kwargs), 'tuple -> list'],
        ['immutable', fmt(prototype.immutable), fmt(rebuilt.immutable), '保留'],
        ['options', fmt(prototype.options), fmt(rebuilt.options), '保留'],
    ])
    print()

    print('同一条直接调用，四种落地方式的 args 容器：')
    rows = []
    cases = [
        ('direct apply_async (eager)', 'S-fid/direct-async',
         lambda: TASKS['sink'].s((1, 2)).apply_async((7,))),
        ('direct apply (eager)', 'S-fid/direct-apply',
         lambda: TASKS['sink'].s((1, 2)).apply((7,))),
        ('chain eager', 'S-fid/chain',
         lambda: chain(TASKS['source'].s(), TASKS['sink'].s((1, 2))).apply_async()),
        ('chain reassembled', 'S-fid/chain-rt',
         lambda: rebuild(to_payload(chain(TASKS['source'].s(),
                                          TASKS['sink'].s((1, 2))))).apply_async()),
    ]
    for label, branch, factory in cases:
        outcome = run(branch, factory)
        info = summary(branch)
        rows.append([branch, label, fmt(info['args']), fmt(info['kwargs']),
                     '%s(runs=%d)' % (outcome[0], info['runs'])])
    table(['分支', '路径', '下游 args', '下游 kwargs', '结果/次数'], rows)
    print('  eager 的 apply_async 会把 body 过一遍序列化（celery/app/task.py 的 task_always_eager 分支），')
    print('  所以嵌套 tuple 变成 list；eager 的 chain.apply 和 Signature.apply 不过序列化，tuple 原样保留。')
    print()

    print('“重建后是否一致”的边界：payload 里少一个 immutable 键就不是同一条签名了。')
    raw = to_payload(proto(True).set(queue='baked-q'))
    variants = [
        ('完整 payload', raw),
        ('删掉 immutable 键', {k: v for k, v in raw.items() if k != 'immutable'}),
        ('immutable 写成字符串 "true"', dict(raw, immutable='true')),
        ('options 为 null', dict(raw, options=None)),
    ]
    rows = []
    for index, (label, data) in enumerate(variants):
        branch = 'S-fid/damage-%d' % index
        try:
            candidate = rebuild(data)
        except Exception as exc:               # noqa: BLE001
            rows.append([branch, label, 'build failed', type(exc).__name__, '-', '-'])
            continue
        outcome = run(branch, lambda c=candidate: c.apply_async((7,), {'tag': 'caller'}))
        info = summary(branch)
        rows.append([branch, label, str(candidate.immutable), fmt(info['args']),
                     fmt(info['kwargs']), '%s(runs=%d)' % (outcome[0], info['runs'])])
    table(['分支', 'payload 变体', 'immutable', '下游 args', '下游 kwargs', '结果/次数'], rows)
    print('  缺 immutable 键时值为 None（假），可变分支被静默恢复；options 变 None 则在 _merge 里直接 TypeError。')
    print('  这两种“损坏”都不会在反序列化时报错，只有执行时才暴露。')


# --------------------------------------------------------------------------
# section 5 -- failure, errback, reuse
# --------------------------------------------------------------------------
def section_failure():
    rule('5. 中间节点失败：后续节点 / errback 输入 / 原型是否被污染')

    print('5.1 eager 链（source -> boom -> sink(3, tag="io")），errback 挂在 boom 上')
    prototype = proto(False)
    branch = 'S-mut/fail/eager'
    boom_with_errback = TASKS['boom'].s().set(link_error=TASKS['err_inline'].s())
    outcome = run(branch, lambda: chain(TASKS['source'].s(), boom_with_errback,
                                        prototype).apply_async())
    bodies = [r for r in RECORDS if r['branch'] == branch and r['kind'] == 'body']
    pairs = []
    for rec in bodies:
        if rec['task'] not in pairs:
            pairs.append(rec['task'])
    errback = next((r for r in bodies if r['task'] == 'diag.err_inline'), None)
    info = summary(branch)
    print('  结果:', outcome)
    print('  实际执行过的节点与次数:', ', '.join(
        '%s x%d' % (name, COUNTS[(branch, name)]) for name in pairs))
    print('  下游 sink 执行次数:', info['runs'], '(失败后不再往下走)')
    print('  errback 分支: 内联直调（不是任务消息），收到 request.args=%s request.kwargs=%s'
          % (fmt(errback['errback_args']) if errback else '-',
             fmt(errback['errback_kwargs']) if errback else '-'))
    print('  errback 的 request.chain:',
          fmt([t['task'] for t in (errback['errback_chain'] if errback else [])]),
          '(eager 不走 chain 字段，下游节点只存在于本地 tasks 列表里，见 5.2 的对照)')
    print()

    print('5.2 同一条链改成 worker 消息 + 模拟失败（调真实 backend 方法，不发消息）')
    wire_proto = proto(False)
    message = publish_capture(
        chain(TASKS['source'].s(), TASKS['boom'].s().set(link_error=TASKS['err_inline'].s()),
              wire_proto))
    print('  首个消息: task=%s args=%s queue=%s' % (message['name'], fmt(message['args']),
                                                    message['options'].get('queue')))
    print('  chain 字段（按存储顺序，末位在前）:',
          [(t['task'], list(t['args']), t['options'].get('task_id', '')[:8])
           for t in message['chain']])
    first = message['chain'][-1]
    exc = ValueError('boom-from-middle-node')
    app.backend._fail_chain(message['chain'], exc)              # celery/backends/base.py:319
    # The worker rebuilds the failed task's request from the message: the
    # errbacks of a chain step are its own ``link_error`` option, and
    # ``send_task`` wraps them with ``maybe_list`` (celery/app/base.py:1195).
    # ``args`` is what the worker actually ran the task with: the previous
    # node's retval prepended to the signature's own args, i.e. (7,).
    ctx = Context({
        'id': first['options']['task_id'], 'root_id': first['options']['task_id'],
        'errbacks': maybe_list(first['options'].get('link_error')),
        'chain': message['chain'], 'task': first['task'],
        'args': (7,) + tuple(first['args']), 'kwargs': dict(first['kwargs']),
        'delivery_info': {'is_eager': True}, 'called_directly': False,
    })
    STATE['branch'] = 'S-mut/fail/wire'
    app.backend._call_task_errbacks(ctx, exc, 'simulated-traceback')   # base.py:391
    tally('S-mut/fail/wire')
    rows = []
    for node in message['chain']:
        node_id = node['options'].get('task_id')
        rows.append([node['task'], node_id[:8], app.AsyncResult(node_id).state])
    table(['chain 字段里的节点', 'task_id', '失败后状态'], rows)
    wire_errback = next((r for r in RECORDS
                         if r['branch'] == 'S-mut/fail/wire'
                         and r['kind'] == 'body'
                         and r['task'] == 'diag.err_inline'), None)
    print('  errback 执行次数:', COUNTS[('S-mut/fail/wire', 'diag.err_inline')],
          '；收到 request.args =', fmt(wire_errback['errback_args']) if wire_errback else '-')
    print('  后续节点没有运行（执行次数 0），但被 _fail_chain 标成 FAILURE（留在链上、状态被写坏）。')
    print()

    print('5.3 失败之后，用同一份原型再建一条成功链（是否被上一次的父结果/选项污染）')
    rows = []
    for label, immutable in (('mutable  (s)', False), ('immutable(si)', True)):
        prototype = proto(immutable)
        before = dict(prototype)
        run('S%s/fail/pre' % ('-mut' if not immutable else '-imm'),
            lambda p=prototype: chain(TASKS['source'].s(),
                                      TASKS['boom'].s().set(link_error=TASKS['err_inline'].s()),
                                      p).apply_async())
        after_failure = dict(prototype)
        branch = 'S%s/reuse' % ('-mut' if not immutable else '-imm')
        outcome = run(branch, lambda p=prototype: chain(TASKS['source'].s(), p).apply_async())
        info = summary(branch)
        rows.append([branch, label, fmt(info['args']), fmt(info['kwargs']),
                     '%s(runs=%d)' % (outcome[0], info['runs']),
                     'unchanged' if before == after_failure else 'CHANGED'])
    table(['分支', '原型', '重放后下游 args', '下游 kwargs', '结果/次数', '原型'], rows)
    print('  7 只出现一次（(7, 3) 而不是 (7, 7, 3)）：上一次的父结果没有留在原型里；')
    print('  原型 args/kwargs/options 在失败前后逐字节相同。')
    print()

    print('5.4 但 freeze() 会污染原型选项 —— 与失败无关，只要拿原型直接 freeze 就会发生')
    prototype = proto(False)
    chain(TASKS['source'].s(), prototype).freeze()          # 注意：没有 clone
    print('  chain(...).freeze() 之后原型的 options:', fmt(dict(prototype.options)))
    ids = []
    for index in range(2):
        branch = 'S-mut/freeze-reuse-%d' % index
        run(branch, lambda p=prototype: chain(TASKS['source'].s(), p).apply_async())
        body = next((r for r in RECORDS if r['branch'] == branch
                     and r['kind'] == 'body' and r['task'] == 'diag.sink'), None)
        ids.append(body['task_id'] if body else None)
    print('  两次重放的下游 task_id:', [i[:8] if i else None for i in ids],
          '相同' if ids[0] == ids[1] else '不同')
    clean = proto(False)
    chain(TASKS['source'].s(), clean).clone().freeze()
    print('  clone().freeze() 之后原型的 options:', fmt(dict(clean.options)), '(未被写回)')
    print('  所以“原型不被上一次结果污染”成立，但“原型不被上一次冻结污染”不成立；')
    print('  任何先 freeze 再重放的路径都会复用同一个 task_id（celery/canvas.py:662-675）。')

# --------------------------------------------------------------------------
# section 6 -- errback dispatch branches
# --------------------------------------------------------------------------
def section_errback_matrix():
    rule('6. errback 的两条分派分支：内联直调 vs 当任务重新投递（执行次数）')
    print('分类逻辑在 celery/backends/base.py:377-389（_errback_arity_greater），')
    print('分派在 celery/backends/base.py:391-441（_call_task_errbacks）。')
    print()
    print('规则：可变签名 s(...) 的自带实参也算进“剩余参数”；不可变 si(...) 只数任务头本身；')
    print('      剩余参数 > 1 → 内联 errback(request, exc, traceback)；')
    print('      否则 → group(...).apply((task_id,)) 重新投递。')
    print()

    cases = [
        ('s()        arity 1', TASKS['err_task'].s()),
        ('s("pin")   arity 1', TASKS['err_task'].s('pin')),
        ('si()       arity 1', TASKS['err_task'].si()),
        ('si("pin")  arity 1', TASKS['err_task'].si('pin')),
        ('s()        arity 2', TASKS['err_pair'].s()),
        ('s("pin")   arity 2', TASKS['err_pair'].s('pin')),
        ('si()       arity 2', TASKS['err_pair'].si()),
        ('si("pin")  arity 2', TASKS['err_pair'].si('pin')),
    ]
    rows = []
    for index, (label, errback) in enumerate(cases):
        task_name = errback.task
        branch = 'S-err/%d' % index
        log_start = len(LOGS)
        outcome = run(branch, lambda e=errback: chain(
            TASKS['source'].s(), TASKS['boom'].s().set(link_error=e)).apply_async())
        bodies = [r for r in RECORDS if r['branch'] == branch and r['kind'] == 'body'
                  and r['task'] == task_name]
        dispatches = [r for r in RECORDS if r['branch'] == branch and r['kind'] == 'dispatch'
                      and r['task'] == task_name]
        verdicts = [r for r in RECORDS if r['branch'] == branch
                    and r['kind'] == 'errback-classify']
        inline_slot = bool(verdicts[-1]['arity_greater_than_1']) if verdicts else None
        if dispatches:
            style = 'inline(errback(request, exc, tb))' if inline_slot else 'group(...).apply((task_id,))'
        else:
            style = 'inline 分支但任务体抛错，无任务执行' if inline_slot else '未走到分派'

        branch_logs = LOGS[log_start:]
        if bodies:
            detail = 'body 收到 %s' % fmt(bodies[-1]['args'])
        elif dispatches:
            detail = next((l['message'] for l in branch_logs
                           if 'raised unexpected' in l['message']), '')
            if not detail:
                hit = next((l for l in branch_logs if l['exc']), None)
                detail = hit['exc'] if hit else ''
        else:
            hit = next((l for l in branch_logs if l['exc']), None)
            detail = ('Errback raised %s' % hit['exc']) if hit else ''

        rows.append([branch, label, str(errback.immutable),
                     '有' if inline_slot else '无',
                     style, str(len(bodies)), compact(detail),
                     '%s(runs=%d)' % (outcome[0], len(bodies))])
    table(['分支', 'errback 签名', 'immutable', '剩余参数>1', '分派分支', '执行次数',
           '第一手证据', '外层结果'],
          rows, widths=[12, 20, 10, 10, 32, 9, 52, 18])
    print()
    print('  规律（看“剩余参数>1”这一列，它就是 base.py:377-389 的判定）：')
    print('  * 不可变 si(...) 的实参不计入剩余参数，所以 si("pin") 仍按任务头的 arity 分类；')
    print('    任务头 arity 2 的 si("pin") 走内联分支，但 immutable 短路让实参只剩 "pin"，')
    print('    结果被调用成 err_pair("pin") → TypeError（内联传进来的 request/exc/tb 被丢掉）；')
    print('  * 可变 s("pin") 的实参被 partial 掉，arity 2 的任务头只剩 1 个参数 → 掉回重新投递分支，')
    print('    于是 err_pair 收到 (失败 task_id, "pin") —— 同一个任务、同一个 s，多一个自有实参就换了分支。')
    print('  * 内联分支直接调任务体（没有消息、没有 trace），失败只写一条 "Errback ... raised an exception"；')
    print('    重新投递分支会真的跑一个任务，所以执行次数的差别就是两种分派的直接证据。')
    print('  * 两种分支的“参数不对”都不会让失败任务本身变成别的状态：外层仍然是 FAILURE。')
    print()

    print('6.1 同一个 errback 对象挂在不同层级，行为也不一样：')
    rows = []
    for level in ('per-task', 'chain-level'):
        for shape in ('Task 对象', '签名对象'):
            errback = TASKS['err_inline'] if shape == 'Task 对象' else TASKS['err_inline'].s()
            branch = 'S-err/level-%s-%s' % (level, 'obj' if shape == 'Task 对象' else 'sig')
            if level == 'per-task':
                factory = lambda e=errback: chain(                  # noqa: E731
                    TASKS['source'].s(), TASKS['boom'].s().set(link_error=e)).apply_async()
            else:
                factory = lambda e=errback: chain(                  # noqa: E731
                    TASKS['source'].s(), TASKS['boom'].s()).set(link_error=e).apply_async()
            outcome = run(branch, factory)
            rows.append([branch, level, shape,
                         '%s(%s)' % (outcome[0], outcome[1] if len(outcome) > 1 else ''),
                         COUNTS[(branch, 'diag.err_inline')]])
    table(['分支', '挂载层级', 'errback 形态', '结果', 'errback 执行次数'], rows)
    print('  原因：per-task 的 link_error 会随 task.clone() 被 deepcopy，PromiseProxy 变成真正的 Task')
    print('  （不可迭代 → maybe_list 包成 [Task]）；chain-level 的选项留在 chain 上不被 clone，')
    print('  PromiseProxy 自带 __iter__ → is_list() 为真 → maybe_list 原样返回 → 迭代时 TypeError。')
    print('  这是“同一条签名、同一份代码路径”下唯一会直接抛错的分支。')


# --------------------------------------------------------------------------
# section 7 -- branch index
# --------------------------------------------------------------------------
def section_index():
    rule('7. 输出到代码分支的对照表')
    rows = [
        ['S-*-mut：父结果进 args', 'celery/canvas.py:594-595',
         'Signature._merge 非 immutable：tuple(args) + tuple(self.args)'],
        ['S-*-imm：父结果被丢弃', 'celery/canvas.py:592-593',
         'Signature._merge immutable 短路：返回 self.args / self.kwargs'],
        ['直连 eager 的 args/kwargs', 'celery/canvas.py:509-521',
         'Signature.apply -> _merge -> self.type.apply(args, kwargs, **options)'],
        ['链尾 eager 的父结果', 'celery/canvas.py:1572-1574',
         '_chain.apply 传 (last.get(),)，每个后继节点都收到一份'],
        ['链尾 worker 的父结果', 'celery/app/trace.py:446-452',
         '_dispatch_callbacks_and_chain 用 retval 作为下一节点首个实参'],
        ['链首拿到部分参数', 'celery/canvas.py:1434-1440',
         'prepare_steps 只对 is_first_task 做 task.clone(args, kwargs)'],
        ['immutable 签名接受 clone 覆盖', 'celery/canvas.py:598-633',
         'clone(args/kwargs) 走 _merge，immutable 时忽略覆盖（options 仍生效）'],
        ['worker 后续节点失败状态', 'celery/backends/base.py:319-374',
         '_fail_chain 逐个 store_result(FAILURE)，节点因此“留在链上但被标失败”'],
        ['errback 分类', 'celery/backends/base.py:377-389',
         '_errback_arity_greater：可变签名把自带 args 计入剩余参数'],
        ['errback 内联分支', 'celery/backends/base.py:415',
         'errback(request, exc, traceback) —— 直接调用任务体'],
        ['errback 任务分支', 'celery/backends/base.py:435-443',
         'group(old_signature).apply((task_id,), ...) —— 只给失败任务 id'],
        ['eager 链遇错的短路', 'celery/canvas.py:1576-1577',
         'EagerResult 为 IGNORED/REJECTED 才 break；FAILURE 通过 last.get() 抛出'],
        ['freeze 写回 task_id/reply_to', 'celery/canvas.py:662-675',
         'opts 就是 self.options，没有 clone 时直接改原型'],
        ['eager 直连的 body 序列化', 'celery/app/task.py:736-754',
         'task_always_eager 下先 dumps/loads，tuple 变 list'],
        ['eager 链的选项覆盖', 'celery/canvas.py:1545-1574',
         'task_options = dict(self.options, **options) 被传给每个 task'],
    ]
    table(['报告中的分支', '位置', '说明'], rows, widths=[34, 30, 60])


# --------------------------------------------------------------------------
# section 7b -- what the matrix means
# --------------------------------------------------------------------------
def section_conclusions():
    rule('7b. 结论：哪些一致、哪些不一致（都能在第 2/4/5/6 节找到对应行）')
    points = [
        ('s / si 的语义在“直连 eager”和“从数据重建”之间一致',
         'S-mut/direct/mem 与 S-mut/direct/data 都是 (7, 3)/{tag=caller}；\n'
         '     S-imm/direct/mem 与 S-imm/direct/data 都是 (3,)/{tag=io}。'),
        ('s / si 的语义在“链尾 eager”和“链尾重建”之间也一致',
         'S-mut/chain/mem 与 S-mut/chain/data 都是 (7, 3)；S-imm 都是 (3,)。'),
        ('不一致 1：链上的调用方 kwargs 不往下传',
         'S-mut/chain/tag-to-head 的 source 收到 {tag=caller}，下游仍是 {tag=io}；\n'
         '     只有直连分支 S-mut/direct/mem 的下游看到 caller。'),
        ('不一致 2：队列/优先级 option 在 eager 与 worker 下取不同来源',
         'S-mut/opt-direct / S-mut/opt-chain 用调用方给的 caller-q / chain-q；\n'
         '     S-mut/opt-wire 的 chain 字段仍是 baked-q/3（worker 实际会用这个）。'),
        ('不一致 3：序列化会改容器类型；缺字段时语义会变',
         'S-fid/direct-async 与 S-fid/chain-rt 的嵌套 tuple 变 list；\n'
         '     S-fid/direct-apply 与 S-fid/chain 保持 tuple。\n'
         '     payload 里删掉 immutable 键 → S-fid/damage-1 静默退回可变分支；\n'
         '     options 变 null → S-fid/damage-3 执行时报 TypeError。'),
        ('不一致 4：失败后 eager 与 worker 对后续节点的处理不同',
         'S-mut/fail/eager 后续 sink 执行 0 次且直接抛异常；\n'
         '     S-mut/fail/wire 后续 sink 执行 0 次但被写成 FAILURE，errback 照常触发。'),
        ('原型没有被父结果污染，但会被 freeze 污染',
         'S-mut/reuse 与 S-imm/reuse 的 args 分别是 (7, 3) 与 (3,)，原型 unchanged；\n'
         '     S-mut/freeze-reuse-0/1 的下游 task_id 相同（freeze 写回了原型 options）。'),
        ('errback 的实参来源完全取决于 s / si，且分派分支不同',
         'S-err/0 收到失败 task_id（重新投递）；S-err/3 收到 "pin"（重新投递）；\n'
         '     S-err/5 收到 (task_id, "pin")（重新投递）；S-err/4/6/7 走内联分支并 TypeError。'),
        ('唯一会直接抛错的分支：chain-level + Task 对象 errback',
         'S-err/level-chain-level-obj 抛 TypeError（PromiseProxy 被当成可迭代序列），\n'
         '     而同一对象挂在 per-task 上时 S-err/level-per-task-obj 正常执行。'),
    ]
    for index, (title, body) in enumerate(points, 1):
        print('%d) %s' % (index, title))
        print('     ' + body)
    print()
    print('一句话：只看 get() 的返回值，s 和 si 在 4 种执行方式下看起来只是“数字多少”的差别；')
    print('把 args/kwargs/option/执行次数/失败状态摊开后，它们走的是 3 条不同的代码路径，')
    print('其中 eager 与 worker、直连与链尾、内联与重建各有各的偏差。')


# --------------------------------------------------------------------------
# optional: real embedded worker on the memory transport
# --------------------------------------------------------------------------
def section_embedded_worker():
    rule('8. 可选：真 worker（memory:// + solo pool）复核同一组分支')
    try:
        from kombu import Queue
        from celery.contrib.testing.worker import start_worker
    except Exception as exc:                    # noqa: BLE001
        print('  跳过：', exc)
        return

    app.conf.update(
        task_always_eager=False,
        task_queues=(Queue('celery'), Queue('chain-q'), Queue('caller-q'), Queue('baked-q')),
        task_default_queue='celery',
    )
    rows = []
    saved_eager = app.conf.task_always_eager
    app.conf.task_always_eager = False
    try:
        with start_worker(app, pool='solo', concurrency=1,
                          perform_ping_check=False, loglevel='critical'):
            for label, immutable in (('mutable  (s)', False), ('immutable(si)', True)):
                for mode in ('direct', 'chain'):
                    prototype = proto(immutable).set(queue='baked-q')
                    branch = 'S%s/worker/%s' % ('-mut' if not immutable else '-imm', mode)
                    if mode == 'direct':
                        def factory(p=prototype):
                            result = p.apply_async((7,), {'tag': 'caller'}, queue='caller-q')
                            return result.get(timeout=20, propagate=False)
                    else:
                        def factory(p=prototype):
                            result = chain(TASKS['source'].s(), p).apply_async(queue='chain-q')
                            return result.get(timeout=20, propagate=False)
                    outcome = run(branch, factory)
                    info = summary(branch)
                    seen = info['seen_in_request'] or {}
                    rows.append([branch, label, mode, fmt(info['args']), fmt(info['kwargs']),
                                 fmt(seen.get('routing_key')),
                                 '%s(runs=%d)' % (outcome[0], info['runs'])])
    except Exception as exc:                    # noqa: BLE001
        print('  嵌入式 worker 不可用，跳过：', type(exc).__name__, exc)
        return
    finally:
        app.conf.update(task_always_eager=saved_eager)
    table(['分支', '原型', '调用方式', '下游 args', '下游 kwargs', '实际队列', '结果/次数'], rows)
    print('  与第 2 节一致：s 拿到 7、调用方 tag 生效；si 只拿到 3、tag 保持 io。')
    print('  与第 3 节一致：worker 下烘焙的 queue 胜出，eager 链下链级 queue 胜出。')


# --------------------------------------------------------------------------
def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--verbose', action='store_true', help='dump every recorded event')
    parser.add_argument('--embedded-worker', action='store_true',
                        help='also run the same branches on a real embedded worker')
    args = parser.parse_args(argv)

    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except Exception:                            # noqa: BLE001
        pass

    rule('0. 运行环境')
    import celery as celery_pkg
    print('celery       :', celery_pkg.__version__, celery_pkg.__file__)
    print('broker       : memory://   backend: cache+memory://')
    print('task_always_eager =', app.conf.task_always_eager,
          ' task_eager_propagates =', app.conf.task_eager_propagates)
    print('记录方式：包装 Task.apply 记下每个节点被调用时的 args/kwargs/options，')
    print('          任务体本身再记一次实际收到的 args/kwargs，二者交叉验证。')

    section_prototypes()
    section_matrix()
    section_option_precedence()
    section_fidelity()
    section_failure()
    section_errback_matrix()
    section_index()
    section_conclusions()
    if args.embedded_worker:
        section_embedded_worker()

    rule('9. 总执行次数（每个分支、每个任务体）')
    table(['分支', '任务', '执行次数'],
          [[branch, task_name, str(count)]
           for (branch, task_name), count in sorted(COUNTS.items())])

    if args.verbose:
        rule('10. 原始事件流水')
        for index, rec in enumerate(RECORDS):
            print('%03d %-28s %-13s %-14s %s' % (
                index, rec['branch'], rec['kind'], rec.get('task'),
                {k: v for k, v in rec.items() if k not in ('branch', 'kind', 'task')}))
    return 0

if __name__ == '__main__':
    sys.exit(main())
