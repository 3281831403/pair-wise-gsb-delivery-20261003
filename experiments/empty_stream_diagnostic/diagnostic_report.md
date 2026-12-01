# websockets 空迭代器 / 空消息协议诊断报告

- 生成时间（UTC）：2026-12-01T20:24:39+00:00
- Python：3.12.14（Windows-11-10.0.26200-SP0）
- websockets：`17.5.dev0+gunknown`
- 库来源：`F:\GSB\workspaces\midnight-personal-110-20261202\native\56619\src\websockets\__init__.py`
- 仓库快照：`51809fc`
- 观测方式：仅使用库公开入口（`websockets.serve` / `connect` / `send` / 异步迭代 `recv`）；
  另加一个透明 TCP 中继 + 被动 RFC 6455 帧解析器记录真实 opcode/FIN，未改写库内部状态。
- 压缩：两端均显式 `compression=None` 关闭 permessage-deflate，tap 记录的 payload 即原始字节；
  opcode/FIN/分片边界结论与压缩无关（库默认会协商 deflate，那时数据帧带 RSV1 且 payload 为压缩字节）。
- 复跑：`python experiments/empty_stream_diagnostic/diagnose_empty_stream.py`

## 1. 结论速览

三种被适配器当成同一业务信号的输入，在协议层是**三种不同事实**：零产出迭代器让 `send` 在拉到第一个 item 前就 `return`，**一个帧都不发**；只产出一次 `b""` 会发出 `BINARY(FIN=0,len=0)` + 库补的 `CONTINUATION(FIN=1,len=0)`，对端重组出 `b""`（`bytes`）；只产出一次 `""` 对应 `TEXT(FIN=0,len=0)` + `CONTINUATION(FIN=1,len=0)`，对端重组出 `""`（`str`）。显式 `send(b"")` / `send("")` 则各是**单个** `FIN=1` 的空数据帧。

| 用例 | sender 结果 | 线上真实帧（c→s） | 接收方完成的消息/异常 | 用例后连接状态 |
| --- | --- | --- | --- | --- |
| stream-none（零产出） | `send` 正常返回 | 无帧（0 frames） | 对端无任何消息；连接保持 OPEN | OPEN / close_code=None |
| stream-one-empty-bytes（一次 `b""`） | `send` 正常返回 | BINARY FIN=0 len=0；CONT FIN=1 len=0 | `b''`（`bytes`，1 条） | OPEN |
| stream-one-empty-text（一次 `""`） | `send` 正常返回 | TEXT FIN=0 len=0；CONT FIN=1 len=0 | `''`（`str`，1 条） | OPEN |
| control `send(b"")` | `send` 正常返回 | BINARY FIN=1 len=0（单帧） | `b''`（`bytes`，1 条） | OPEN |
| control `send("")` | `send` 正常返回 | TEXT FIN=1 len=0（单帧） | `''`（`str`，1 条） | OPEN |
| boundary `send('BOUNDARY-MARKER-001')` | `send` 正常返回 | TEXT FIN=1 len=19（单帧） | `BOUNDARY-MARKER-001`（`str`） | OPEN |
| boom 流（第一段后抛 AppStreamError） | 调用方收到 `AppStreamError` | BINARY FIN=0 len=25；CLOSE FIN=1 code=1011 | 第一段**未完成**；server 收到 1011 时碎片未完成，回 `CLOSE 1002`；handler 抛 ConnectionClosedError（received 1011; sent 1002） | CLOSED（客户端 `ws.close_code` 见第 5 节说明） |

## 2. 主连接真实帧明细（同一条回环连接，按线上顺序）

| # | 方向 | FIN | opcode | payload 长度 | payload 预览 | close code |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | c->s | FIN=0 | BINARY(2) | 0 | b'' |  |
| 2 | c->s | FIN=1 | CONTINUATION(0) | 0 | b'' |  |
| 3 | c->s | FIN=0 | TEXT(1) | 0 | '' |  |
| 4 | c->s | FIN=1 | CONTINUATION(0) | 0 | b'' |  |
| 5 | c->s | FIN=1 | BINARY(2) | 0 | b'' |  |
| 6 | c->s | FIN=1 | TEXT(1) | 0 | '' |  |
| 7 | c->s | FIN=1 | TEXT(1) | 19 | 'BOUNDARY-MARKER-001' |  |
| 8 | c->s | FIN=1 | CLOSE(8) | 2 | close code=1000 reason='' | 1000 |
| 9 | s->c | FIN=1 | CLOSE(8) | 2 | close code=1000 reason='' | 1000 |

各发送用例在 `send` 返回后、经中继 tap 关联到的帧：

| 用例 | send 结果 | send 后 state | close_code | 关联到的真实帧 |
| --- | --- | --- | --- | --- |
| stream-none | returned | OPEN |  | （无帧） |
| stream-one-empty-bytes | returned | OPEN |  | c->s BINARY FIN=0 len=0; c->s CONTINUATION FIN=1 len=0 |
| stream-one-empty-text | returned | OPEN |  | c->s TEXT FIN=0 len=0; c->s CONTINUATION FIN=1 len=0 |
| control-explicit-empty-bytes | returned | OPEN |  | c->s BINARY FIN=1 len=0 |
| control-explicit-empty-text | returned | OPEN |  | c->s TEXT FIN=1 len=0 |
| boundary-marker | returned | OPEN |  | c->s TEXT FIN=1 len=19 |

## 3. 接收方完成的消息及其 Python 类型（库 `recv`/异步迭代观测）

连接 `main`（path `/?case=main`）handler 正常结束方式：`clean-iteration-end`，结束时 `ws.close_code=1000`。

| 序号 | 消息 repr | Python 类型 | len |
| --- | --- | --- | --- |
| 0 | b'' | `bytes` | 0 |
| 1 | '' | `str` | 0 |
| 2 | b'' | `bytes` | 0 |
| 3 | '' | `str` | 0 |
| 4 | 'BOUNDARY-MARKER-001' | `str` | 19 |

连接 `failure`（path `/?case=failure`）：

- 完成的消息数：0（被第一段碎片挂起的组装从未等到 FIN）
- handler 结束：`raised`
- 接收异常：`websockets.exceptions.ConnectionClosedError`：received 1011 (internal error) error in fragmented message; then sent 1002 (protocol error) incomplete fragmented message
- 异常携带 close code：`1011`；handler 结束时 `ws.close_code=1011`

## 4. 异常用例：sender 异常、连接状态与下一次发送

| 观测点 | 结果 |
| --- | --- |
| boom 流式 `send()` 结果 | raised |
| sender 看到的异常 | `__main__.AppStreamError`: upstream application failed after first segment |
| `send()` 返回时 `ws.state` | CLOSED |
| `send()` 返回时 `ws.close_code` | 1006 |
| settle 后是否到 CLOSED | True |
| 下一次发送前 state / close_code | CLOSED / 1006 |
| 下一次 `ws.send('NEXT-SEND-AFTER-BOOM')` 结果 | raised |
| 下一次发送异常 | `websockets.exceptions.ConnectionClosedError`: sent 1011 (internal error) error in fragmented message; no close frame received |
| 异常中的 close code（rcvd/sent） | rcvd=None sent=1011 |
| 探针后 state / close_code | CLOSED / 1006 |

failure 连接全部真实帧：

| # | 方向 | FIN | opcode | payload 长度 | payload 预览 | close code |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | c->s | FIN=0 | BINARY(2) | 25 | b'first-segment-before-boom' |  |
| 2 | c->s | FIN=1 | CLOSE(8) | 29 | close code=1011 reason='error in fragmented message' | 1011 |
| 3 | s->c | FIN=1 | CLOSE(8) | 31 | close code=1002 reason='incomplete fragmented message' | 1002 |

## 5. 机制解释：类型何时决定、谁判定空输入、边界来自哪里

**消息类型的决定时点。** `Connection.send` 先处理非迭代的 `str`/bytes-like 分支（`src/websockets/asyncio/connection.py:479` 与 `:486`），调用 `send_text` / `send_binary` 时 opcode 在调用当下就由 Python 类型确定，且默认 `fin=True`。传入异步迭代器时走 `AsyncIterable` 分支（`src/websockets/asyncio/connection.py:559`）：类型不是在 `send` 入口决定，而是在 **第一次 `await anext(achunks)` 拿到第一个 item 之后**，由 `isinstance(chunk, str)` / `isinstance(chunk, BytesLike)` 决定首帧 opcode（`:570` 与 `:578`），首帧一律以 `fin=False` 发出。对端 `Assembler.get` 则用**首帧 opcode** 决定重组后的 Python 类型：`decode = frame.opcode is TEXT`（`src/websockets/asyncio/messages.py` 的 `Assembler.get`），TEXT → `str`（UTF-8 解码），BINARY → `bytes`。

**哪一层判定「空输入」。** 零产出迭代器的空判定发生在**库的发送入口**：`chunk = await anext(achunks)` 抛 `StopAsyncIteration` 被 `except StopAsyncIteration: return` 捕获（`src/websockets/asyncio/connection.py:561-564`），此时 `send_in_progress` 尚未创建、没有任何 `protocol.send_*` 调用，所以**线上零帧**，对端 Assembler 不会为这次调用产出任何消息，下一条边界标记成为对端收到的下一条消息。这不是 WebSocket 协议层的「空消息」——协议里不存在「调用过 send 但没有内容」的信号，静默与「适配器根本没调用 send」在线上不可区分。

对于只产出一次 `b""` / `""` 的迭代器，库**没有任何针对空载荷的特判**：空值只是长度为 0 的 fragment payload。因为迭代器路径把第一个 item 也当作「首片」并以 `fin=False` 发出，所以这个空首帧**不结束消息**；迭代耗尽后，库无条件补一帧 `self.protocol.send_continuation(b"", fin=True)`（`src/websockets/asyncio/connection.py:600-602`）作为终止边界。

**哪些边界来自 continuation 帧。** 迭代器路径下：
- 消息**起点与类型**由第一个数据帧给出：`TEXT(1)` 或 `BINARY(2)`，且 `FIN=0`；
- 迭代器产出的**每个后续 item** 都作为 `CONTINUATION(0)`、`FIN=0` 发送（`src/websockets/asyncio/connection.py:590-598`）；
- 消息**终点（FIN=1）是库合成的空 continuation 帧**（opcode 0，payload 0 字节，FIN=1）；
- 对照之下，显式 `send(b"")` / `send("")` 走非迭代分支，空消息就是**单个** `BINARY/TEXT, FIN=1, len=0` 帧，没有 continuation。

接收端 `Assembler.get` 的完成判据是 `while not frame.fin`：不断收集 CONT 帧，最后 `b"".join(...)` 后按首帧 opcode 解码/返回（`src/websockets/asyncio/messages.py`）。因此「空首片 + 空 FIN-continuation」与「单个 FIN=1 空数据帧」重组结果完全相同（分别是 `b""` 或 `""`），差别只在线上帧形状。

**异常路径与连接状态。** boom 流在第一个片段发出后、于 `async for` 拉取后续 item 时抛出 `AppStreamError`；该异常被 `send` 的 `except Exception` 捕获（`src/websockets/asyncio/connection.py:604-612`），库随即调用 `self.protocol.fail(CloseCode.INTERNAL_ERROR, "error in fragmented message")`：sans-I/O 层发出 `CLOSE(8)`、code=1011（`src/websockets/protocol.py:453-465`），并把解析器换成 discard（按 RFC 6455 7.1.7 不再处理后续数据）。该 except 块里的 `send_context()` 退出时会等待 TCP 连接真正断开（`src/websockets/asyncio/connection.py:906-962`），然后原始应用异常被 `raise` 重新抛出——所以**适配器调用方先看到的是 `AppStreamError`**，而不是 `ConnectionClosed`；等它捕获到时连接通常已 CLOSED。下一次 `send` 在 `send_context` 入口发现状态不是 OPEN，直接抛 `ConnectionClosedError`（携带已发送的 1011 close）。服务端收到 BINARY FIN=0 的首段后一直在等 continuation，随后收到 CLOSE 1011：`recv_frame` 先记录 `close_rcvd=1011`（`src/websockets/protocol.py:706`），紧接着发现 `current_size is not None`（FIN=0 首片的碎片消息尚未完成），抛 `ProtocolError("incomplete fragmented message")`（`src/websockets/protocol.py:711-712`）；`parse()` 的 `except ProtocolError` 转而 `fail(CloseCode.PROTOCOL_ERROR, ...)`（`src/websockets/protocol.py:615-617`），所以线路上服务端回的是 **`CLOSE code=1002` reason=`incomplete fragmented message`**，而不是 1011 回显；随后按服务端角色发起 TCP 关闭（`src/websockets/protocol.py:736-737`）。服务端 handler 的 `recv()` 最终抛 `ConnectionClosedError: received 1011 ...; then sent 1002 ...`，`Assembler` 因连接关闭中止，首段**永远不会被 `recv()` 当成一条完成的消息返回**。

> 观测细节：失败客户端在 `fail()` 后已切换到 discard 解析器，服务端回来的 `CLOSE code=1002`（碎片未完成触发的协议错误，见上）同样被 discard 丢弃、不再写入 `close_rcvd`，因此客户端库公开属性 `ws.close_code` 在 CLOSED 后兜底报告 `1006 ABNORMAL_CLOSURE`（`src/websockets/protocol.py:195-200`）；而中继 tap 在真实线路上完整记录到客户端发出的 `CLOSE code=1011` 与服务端回的 `CLOSE code=1002`，服务端库侧 `ws.close_code` 则保留其收到的 `1011`。**close code 的权威证据以线上帧为准，库状态属性是第二层观测。**

## 6. 适配器如何在「无法提前知道迭代器是否产出」时保留现有接收接口行为

问题的根因不在 websockets：`send(async_iter)` 只能在拉到首项时决定类型，且对零产出静默；业务上「这次没有消息」与「明确交付一个空消息」的区分必须由适配器在自己的边界上做一次显式决策。两种保留现有接收接口（每个流式响应对应一个业务信号、消费方无需改）的做法：

1. **在适配器侧 peek 首项并规范化为空消息帧（推荐用于需要对端也区分的场景）。** 先 `aiter` + `anext` 探测首项；捕获 `StopAsyncIteration` 时显式 `await ws.send(b"")`（或 `send("")`，按接收方期望的类型选择），把「无产出」变成一个**单帧 FIN=1 的真实空消息**；有首项时把首项与剩余迭代器串成 chain 再交给 `send`，类型仍由首项决定：

```python
async def publish_stream(ws, stream, *, empty: bytes | str = b""):
    iterator = aiter(stream)
    try:
        first = await anext(iterator)
    except StopAsyncIteration:
        # 零产出：直接 send(empty_async_iter) 会一个帧都不发。
        # 显式发一个空消息，对端 recv() 一定拿到 b'' 或 ''。
        await ws.send(empty)  # b'' -> 单个 BINARY FIN=1；'' -> TEXT FIN=1
        return

    async def chain():
        yield first
        async for chunk in iterator:
            yield chunk

    await ws.send(chain())  # 首项类型决定 TEXT/BINARY 与分片边界
```

2. **把区分留在适配器自己的接收队列里（不改线上契约）。** 如果现有接收接口是适配器面向本地消费方的队列/异步迭代，可在包装层计数：零产出时向本地队列投递既有的空哨兵（或 `None`）并**不调用 `send`**；产出空 chunk 时按既有约定映射到同一哨兵。这样本地消费方行为完全不变，但要清楚：此时对端（WebSocket 另一侧）只看到静默，无法区分「无消息」与「空消息」——本次诊断的第 1 行与第 2/3 行在线上的差异正是这一点。

补充建议：流式响应中途可能抛异常时，不要让异常在 `send` 的分片中途逃逸后还复用该连接——库已按 1011 失败并关闭连接（本报告第 4 节实证）；适配器应捕获该异常、把它转成自己的业务错误信号，并向调用方说明该回环连接已不可用，下一次发送必须走重连。若希望「第一段之后失败」不污染 WebSocket 连接，应在适配器层先完整消费/缓冲流（或用带外错误通道），再调用 `send`。

## 7. 自检结果

| 结果 | 检查项 | 证据 |
| --- | --- | --- |
| PASS | main connection wire frame sequence matches the six sends | data_frames=[(False, 2, 'BINARY', 0), (True, 0, 'CONTINUATION', 0), (False, 1, 'TEXT', 0), (True, 0, 'CONTINUATION', 0), (True, 2, 'BINARY', 0), (True, 1, 'TEXT', 0), (True, 1, 'TEXT', 19)]; trailing_close=[{'conn': 'main', 'direction': 'c->s', 'seq': 8, 'fin': True, 'opcode': 8, 'opcode_name': 'CLOSE', 'masked': True, 'payload_len': 2, 'payload_preview': "close code=1000 reason=''", 'close_code': 1000}] |
| PASS | zero-yield iterator emits zero frames (no frame before the empty-bytes case) | wire_frames=[] |
| PASS | receiver completes five messages in order with Python types bytes,str,bytes,str,str | reprs=["b''", "''", "b''", "''", "'BOUNDARY-MARKER-001'"] types=['bytes', 'str', 'bytes', 'str', 'str'] |
| PASS | zero-yield case leaves the connection OPEN and the marker is delivered | state=OPEN |
| PASS | boom stream sends BINARY FIN=0 with the first segment then CLOSE 1011 | failure c->s frames=[{'conn': 'failure', 'direction': 'c->s', 'seq': 1, 'fin': False, 'opcode': 2, 'opcode_name': 'BINARY', 'masked': True, 'payload_len': 25, 'payload_preview': "b'first-segment-before-boom'", 'close_code': None}, {'conn': 'failure', 'direction': 'c->s', 'seq': 2, 'fin': True, 'opcode': 8, 'opcode_name': 'CLOSE', 'masked': True, 'payload_len': 29, 'payload_preview': "close code=1011 reason='error in fragmented message'", 'close_code': 1011}] |
| PASS | server answers close-mid-fragment with CLOSE 1002 incomplete fragmented message | failure s->c frames=[{'conn': 'failure', 'direction': 's->c', 'seq': 3, 'fin': True, 'opcode': 8, 'opcode_name': 'CLOSE', 'masked': False, 'payload_len': 31, 'payload_preview': "close code=1002 reason='incomplete fragmented message'", 'close_code': 1002}] |
| PASS | sender sees the original application exception AppStreamError | call=raised exc=__main__.AppStreamError: upstream application failed after first segment |
| PASS | failure connection reaches CLOSED state | before=CLOSED after=CLOSED client_close_code=1006 |
| PASS | next send after the application exception raises ConnectionClosedError | outcome=raised exc=websockets.exceptions.ConnectionClosedError: sent 1011 (internal error) error in fragmented message; no close frame received |
| PASS | server never completes the interrupted first segment as a message | messages=[] handler_error=websockets.exceptions.ConnectionClosedError: received 1011 (internal error) error in fragmented message; then sent 1002 (protocol error) incomplete fragmented message |

**10/10 项自检通过。**
