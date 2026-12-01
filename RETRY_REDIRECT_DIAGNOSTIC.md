# urllib3 Retry / redirect 离线诊断

环境：urllib3 `0.1.dev1`（仓库快照），Python 3.12.14。全过程不访问外部网络。

固定夹具：

1. `GET http://origin.test/start` -> `503`
2. 同一地址、同一方法 -> `503`
3. 同一地址、同一方法 -> `302 Location: http://other.test/final`
4. `GET http://other.test/final` -> `503`
5. 同一目标 -> `ConnectTimeoutError`

传输替身放在 `HTTPConnectionPool._make_request`，其余 `PoolManager`、
`HTTPConnectionPool.urlopen`、状态重试、连接异常重试和重定向逻辑全部走库原实现。
观测器只包装实际发生的 `Retry.increment`、`Retry.new`、`Retry.sleep*` 和
`time.sleep`，不预填未发生的事件。

原配置：

```python
Retry(
    total=4,
    connect=0,
    redirect=1,
    status=3,
    status_forcelist={503},
    allowed_methods={"GET"},
    backoff_factor=0.25,
    respect_retry_after_header=False,
)
```

## Round 1：同一次 PoolManager 调用

入口为 `PoolManager(retries=原配置).request("GET", ...)`，没有在单次请求参数中再次传
`retries`。

| 步 | 实际请求 | 事件 | 计数变化 | 事件后计数 | history（全量） |
|---:|---|---|---|---|---|
| 1 | `GET http://origin.test/start` | `503` | total -1, status -1 | total=3 connect=0 redirect=1 status=2 | `1:GET /start 503` |
| 2 | `GET http://origin.test/start` | `503` | total -1, status -1 | total=2 connect=0 redirect=1 status=1 | `1:GET /start 503; 2:GET /start 503` |
| 3 | `GET http://origin.test/start` | `302 -> http://other.test/final` | total -1, redirect -1 | total=1 connect=0 redirect=0 status=1 | `...; 3:GET http://origin.test/start 302->http://other.test/final` |
| 4 | `GET http://other.test/final` | `503` | total -1, status -1 | total=0 connect=0 redirect=0 status=0 | `...; 4:GET /final 503` |
| 5 | `GET http://other.test/final` | `ConnectTimeoutError` | total -1, connect -1 | attempted（未返回）total=-1 connect=-1 redirect=0 status=0 | `...; 5:GET /final ConnectTimeoutError` |

`read` 和 `other` 在本配置中始终为 `None`，因此未在各行重复列出。

等待判定：

| 步 | `get_backoff_time()` 实际使用的窗口 | planned | 实际 sleep API | 实际 `time.sleep` |
|---:|---|---:|---|---|
| 1 | `1:GET /start 503`（长度 1） | 0 | `Retry.sleep` -> `Retry._sleep_backoff` | 无 |
| 2 | `1:GET /start 503; 2:GET /start 503`（长度 2） | 0.5 | `Retry.sleep` -> `Retry._sleep_backoff` | `0.5s` |
| 3 | empty（最后一条正是 redirect） | 0 | 仅 `Retry.sleep_for_retry` | 无 |
| 4 | `1:GET /final 503`（跨过 redirect 截断） | 0 | `Retry.sleep` -> `Retry._sleep_backoff` | 无 |
| 5 | `GET /final 503; GET /final ConnectTimeoutError`（长度 2） | 0.5 | 无 | 无：先抛 `MaxRetryError` |

## 直接 increment 参考记录

该记录不经过传输，也不调用 `sleep`，只验证前两个 503 的纯状态迁移。

| 步 | 操作 | 事件 | 计数变化 | 事件后计数 | planned | 实际等待 |
|---:|---|---|---|---|---:|---|
| 1 | direct `increment` | `503` | total -1, status -1 | total=3 status=2 history=1 | 0 | 无 |
| 2 | direct `increment` | `503` | total -1, status -1 | total=2 status=1 history=2 | 0.5 | 无（直接 increment 不进入请求循环） |

得到 seed：`Retry(total=2, connect=0, redirect=1, status=1)`，history 长度 2。

## Round 2：显式交接前两次的新 Retry

把上述 seed 作为 `PoolManager().request(..., retries=seed)` 的当前 Retry，从夹具第 3 步
开始独立执行。步骤编号仍保留 3/4/5，以便与 Round 1 对比。

| 步 | 实际请求 | 事件 | 计数变化 | 事件后计数 | 退避窗口 | planned | 实际等待 |
|---:|---|---|---|---|---|---:|---|
| 3 | `GET http://origin.test/start` | `302` | total -1, redirect -1 | total=1 redirect=0 status=1 | empty | 0 | 无；只调用 `sleep_for_retry` |
| 4 | `GET http://other.test/final` | `503` | total -1, status -1 | total=0 redirect=0 status=0 | 仅本步 503 | 0 | 无 |
| 5 | `GET http://other.test/final` | `ConnectTimeoutError` | total -1, connect -1 | attempted total=-1 connect=-1 | 本步 503 + 连接异常 | 0.5 | 无：先抛 `MaxRetryError` |

Round 1 的 #3-#5 与 Round 2 的 #3-#5 在计数、history、退避窗口、planned 和实际
`time.sleep` 日志上完全一致。两轮各重复 2 次，签名一致。

## Redirect 额度耗尽对照

配置改为 `Retry(..., redirect=0)`，夹具只执行到 302。

| 步 | 实际请求 | 事件 | 计数变化 | 事件后计数 |
|---:|---|---|---|---|
| 1 | `GET http://origin.test/start` | `503` | total -1, status -1 | total=3 status=2 |
| 2 | `GET http://origin.test/start` | `503` | total -1, status -1 | total=2 status=1 |
| 3 | `GET http://origin.test/start` | `302` | total -1, redirect -1 | attempted total=1 redirect=-1 |

第 3 步 `increment()` 在创建后继 Retry 后发现 `redirect=-1`，直接抛
`MaxRetryError`（reason 为 `too many redirects`）。因此：

- 不会请求 `http://other.test/final`；
- 不会执行重定向分支里的 `sleep_for_retry(response)`；
- 第 1 步无等待；第 2 步实际等待 `0.5s`；第 3 步无等待。

## 为什么重定向后没有按“3 次连续失败”等待

第 4 步之前的历史看起来有 3 个错误事件（两个 503 加另一个地址的 503），如果简单地按
3 个连续错误计算，会得到：

```text
0.25 * 2 ** (3 - 1) = 1.0s
```

但库实际计算的是：

```python
consecutive_errors_len = len(
    list(takewhile(lambda x: x.redirect_location is None, reversed(history)))
)
```

302 的 `redirect_location` 非空，反向扫描在它处停止。因此第 4 步只看到 redirect 后的
`GET /final 503` 一条事件，长度为 1，`get_backoff_time()` 返回 0，立即重试。

此外，302 分支根本不调用指数退避：

```python
retries.sleep_for_retry(response)
```

它只尊重 `Retry-After`。本夹具没有该响应头，所以重定向本身也不等待。

进入第 3 步的当前 Retry 不是调用者最初持有的 `Retry(total=4, status=3)`，而是
`PoolManager` 从 `response.retries` 取到的
`Retry(total=2, connect=0, redirect=1, status=1)`，其 history 已含两个 503。
Round 1 使用池级 `PoolManager(retries=...)` 入口，没有单次请求 `retries` kw，因此
重定向时不会退回原配置。Round 2 显式交接同一状态的 seed，故 #3-#5 一致。

最终连接异常时，当前 Retry 是 `total=0, connect=0, redirect=0, status=0`。
本次 increment 将 total/connect 都减到 `-1`，`is_exhausted()` 在返回新对象前触发
`MaxRetryError`，因此虽然候选退避为 `0.5s`，实际没有调用 `time.sleep`。

## 对象身份与最终错误关联

- 原配置对象在 Round 1、直接 increment 和 Redirect 对照结束后，计数与 history 均保持
  初始值（history 长度 0），未被修改。
- Round 2 的 seed 在独立调用结束后也保持调用前快照，未被修改。
- 每次 `increment()` 都通过 `new()` 创建新对象，调用者持有的旧对象不变。
- 最终 `MaxRetryError.url == "/final"`，`pool.host == "other.test"`，与实际最后一条
  `GET http://other.test/final` 连接异常请求一致；原因是
  `ConnectTimeoutError: scripted connection reset before response`。

## 复现

```powershell
.\.venv\Scripts\python.exe -m diagnostics.retry_redirect_diagnostic
.\.venv\Scripts\pytest.exe -q -p no:cacheprovider diagnostics\test_retry_redirect_diagnostic.py
```

诊断实现：`diagnostics/retry_redirect_diagnostic.py`。回归测试：
`diagnostics/test_retry_redirect_diagnostic.py`。
