# -*- coding: utf-8 -*-
"""
实验：joblib 线程后端下，Parallel 的"输入预取"与"结果消费"是两条独立时间线。

设置：n_jobs=2, pre_dispatch=2, batch_size=1, backend="threading"。
所有阶段靠 threading.Event 同步，不靠 sleep 猜测（少量 sleep 仅用于
"断言某事在宽限期内没有发生"）。

阶段 A：消费者不读生成器，只放行较晚的一项，观察完成回调是否仍拉动输入迭代器；
        并用 return_as="generator_unordered" 对照说明"能否取到有序首项"是另一回事。
阶段 B：仍未读有序结果时 close() 生成器，观察取消截断了哪些阶段、
        运行中的线程只能自行收尾；随后复用同一 Parallel 实例验证不会收到旧结果。
"""
import threading
import time
import warnings

from joblib import Parallel, delayed

TIMEOUT = 10.0


class Rig:
    """一批任务的同步装置：记录输入拉取、任务开始/结束，并按需放行。"""

    def __init__(self, items, blocking, parallel):
        self.items = items
        self.blocking = set(blocking)          # 需要在同步点等候的项
        self.parallel = parallel
        self.pulled = []                       # 输入迭代器被拉取的顺序记录
        self.pulled_lock = threading.Lock()
        self.started = {i: threading.Event() for i in items}
        self.release = {i: threading.Event() for i in items}
        self.finished = []                     # (item, aborting_flag_at_finish)
        self.finished_lock = threading.Lock()
        for i in items:
            if i not in self.blocking:
                self.release[i].set()          # 非阻塞项直接放行

    def inputs(self):
        for i in self.items:
            with self.pulled_lock:
                self.pulled.append(i)
            yield i

    def snapshot_pulled(self):
        with self.pulled_lock:
            return list(self.pulled)

    def work(self, i):
        self.started[i].set()
        ok = self.release[i].wait(TIMEOUT)
        if not ok:
            raise TimeoutError(f"task {i} was never released")
        with self.finished_lock:
            # 记录任务收尾时 Parallel 是否已处于 abort 状态
            self.finished.append((i, self.parallel._aborting))
        return i

    def wait_started(self, *items):
        for i in items:
            assert self.started[i].wait(TIMEOUT), f"task {i} never started"

    def snapshot_started(self):
        return sorted(i for i in self.items if self.started[i].is_set())


def section(title):
    print("\n" + "=" * 72)
    print(title)
    print("=" * 72)


# ---------------------------------------------------------------------------
# 阶段 A：预取时间线（完成回调驱动） vs 消费时间线（调用方迭代驱动）
# ---------------------------------------------------------------------------
section("阶段 A：消费者不读生成器，完成回调照样预取输入")

par = Parallel(
    n_jobs=2, backend="threading", pre_dispatch=2, batch_size=1,
    return_as="generator",
)
rigA = Rig(items=[0, 1, 2, 3, 4], blocking={0, 1, 2}, parallel=par)

gen = par(delayed(rigA.work)(i) for i in rigA.inputs())
# __call__ 内部已 next(output) 一次，主线程同步预取 pre_dispatch=2 项
rigA.wait_started(0, 1)
time.sleep(0.2)  # 宽限期：确认没有更多事情发生
print(f"[A1] 主线程同步预取后: pulled={rigA.snapshot_pulled()} "
      f"started={rigA.snapshot_started()}")
assert rigA.snapshot_pulled() == [0, 1]
assert rigA.snapshot_started() == [0, 1]

# 消费者线程现在就去取"有序首项"，但任务 0 还被扣在同步点
reader_box = {}
reader = threading.Thread(
    target=lambda: reader_box.setdefault("first", next(gen)), daemon=True)
reader.start()
time.sleep(0.3)
print(f"[A2] 消费者已调用 next(gen)，0.3s 内是否取到: "
      f"{'first' in reader_box}（任务 0 未放行 -> 有序首项不可得）")
assert "first" not in reader_box

# 只放行较晚的一项（任务 1）。消费者什么都没读。
rigA.release[1].set()
rigA.wait_started(2)          # 任务 2 已被派发到空出的 worker 上
time.sleep(0.2)
print(f"[A3] 放行任务 1 后（消费者仍未读）: pulled={rigA.snapshot_pulled()} "
      f"started={rigA.snapshot_started()}")
print("     -> 第三项(2)已由任务 1 的完成回调从输入迭代器拉取并派发；"
      "回调按 n_jobs*batch_size=2 切片，第四项(3)也被预取进 _ready_batches")
assert rigA.snapshot_pulled() == [0, 1, 2, 3]
assert rigA.snapshot_started() == [0, 1, 2]

time.sleep(0.3)
print(f"[A4] 任务 1 已完成、任务 2 已在跑，但消费者仍没取到有序首项: "
      f"{'first' not in reader_box}")
assert "first" not in reader_box

# --- 对照样例：unordered 生成器下，同一时刻消费者能立刻拿到任务 1 的结果 ---
section("对照：return_as='generator_unordered'，同一局面下消费者立即可得")
par_u = Parallel(
    n_jobs=2, backend="threading", pre_dispatch=2, batch_size=1,
    return_as="generator_unordered",
)
rigU = Rig(items=[0, 1, 2], blocking={0, 1}, parallel=par_u)
gen_u = par_u(delayed(rigU.work)(i) for i in rigU.inputs())
rigU.wait_started(0, 1)
rigU.release[1].set()
first_unordered = next(gen_u)   # 任务 0 仍被扣着，但先完成的结果先来
print(f"[A5] 任务 0 仍未放行，unordered 消费者首项 = {first_unordered}")
assert first_unordered == 1
rigU.release[0].set()
rest_u = list(gen_u)
print(f"[A6] 放行任务 0 后 unordered 剩余结果 = {rest_u}")
assert sorted([first_unordered] + rest_u) == [0, 1, 2]

# 回到有序实验：放行任务 0，读者线程才拿到有序首项
rigA.release[0].set()
reader.join(TIMEOUT)
print(f"[A7] 放行任务 0 后，有序消费者首项 = {reader_box['first']}")
assert reader_box["first"] == 0

rigA.release[2].set()
restA = list(gen)   # 消费剩余有序结果（3、4 非阻塞，直接完成）
print(f"[A8] 有序剩余结果 = {restA}")
assert restA == [1, 2, 3, 4]

# ---------------------------------------------------------------------------
# 阶段 B：有序结果未读时 close() 生成器
# ---------------------------------------------------------------------------
section("阶段 B：未读有序结果时关闭生成器（复用同一 Parallel 实例）")

rigB = Rig(items=[100, 101, 102, 103, 104], blocking={100, 101, 102},
           parallel=par)
gen2 = par(delayed(rigB.work)(i) for i in rigB.inputs())
rigB.wait_started(100, 101)
rigB.release[101].set()
rigB.wait_started(102)
time.sleep(0.2)
pre_close_pulled = rigB.snapshot_pulled()
pre_close_started = rigB.snapshot_started()
print(f"[B1] close 前: pulled={pre_close_pulled} "
      f"started={pre_close_started} "
      f"n_dispatched={par.n_dispatched_tasks} "
      f"n_completed={par.n_completed_tasks}")
assert pre_close_pulled == [100, 101, 102, 103]
assert pre_close_started == [100, 101, 102]

close_done = threading.Event()
close_err = []

def closer():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)  # _warn_exit_early
        try:
            gen2.close()
        except BaseException as e:  # noqa
            close_err.append(e)
    close_done.set()

closer_thread = threading.Thread(target=closer, daemon=True)
t_close = time.time()
closer_thread.start()
closer_thread.join(TIMEOUT)
close_elapsed = time.time() - t_close
still_running = [i for i in (100, 102)
                 if not any(x[0] == i for x in rigB.finished)]
print(f"[B2] close() 已返回={close_done.is_set()}（耗时 {close_elapsed:.2f}s），"
      f"_aborting={par._aborting}；"
      f"任务 100/102 仍在后台运行={still_running}")
print(f"     pulled={rigB.snapshot_pulled()} "
      f"started={rigB.snapshot_started()} （无新输入被拉取/无新任务开始）")
# ThreadPool.terminate() 只拒绝新任务、向 worker 投递退出哨兵，
# 不 join 也不杀死正在执行任务的线程 -> close 立即返回，线程自行收尾
assert close_done.is_set() and not close_err
assert still_running == [100, 102]
assert par._aborting is True
assert rigB.snapshot_pulled() == pre_close_pulled   # 104 永远没被拉取
assert rigB.snapshot_started() == pre_close_started # 103 已在 _ready_batches 但永不派发

# 放行仍在运行的任务 100、102：线程无法被杀，只能自行收尾
rigB.release[100].set()
rigB.release[102].set()
deadline = time.time() + TIMEOUT
while time.time() < deadline:   # 等两个后台线程自然跑完
    done_ids = {x[0] for x in rigB.finished}
    if {100, 102} <= done_ids:
        break
    time.sleep(0.05)
time.sleep(0.2)                 # 给完成回调一个执行的宽限期
post_finished = sorted(rigB.finished)
print(f"[B3] close 之后仍完成的任务的收尾记录(item, 收尾时_aborting)="
      f"{[x for x in post_finished if x[0] >= 100]}")
print(f"     pulled={rigB.snapshot_pulled()} "
      f"n_completed_tasks={par.n_completed_tasks}（完成回调被 _aborting 短路，"
      f"不计数、不拉取、不派发）")
assert (100, True) in post_finished and (102, True) in post_finished
assert rigB.snapshot_pulled() == pre_close_pulled
assert par.n_completed_tasks == 1   # 只有 101 在 abort 前被正常登记

# 复用同一个 Parallel 实例发起新调用
gen3 = par(delayed(lambda i: i)(i) for i in [200, 201, 202, 203, 204])
new_results = list(gen3)
print(f"[B4] 同一 Parallel 实例新调用结果 = {new_results}")
# 旧调用中"已派发任务"的结果不会混入（回调被 _aborting/_call_id 短路），
# 但 close 前被预取进 _ready_batches 却未派发的批次 [103] 会漏进新调用：
# _ready_batches 只在 __init__ 创建（parallel.py:1362），_reset_run_tracking
# 与 GeneratorExit 路径都不清空它，新调用的 dispatch_one_batch 优先
# get 到这个旧批次并把它派发出去 -> 103 出现在新结果序列首位。
assert new_results == [103, 200, 201, 202, 203, 204]
print("     -> 旧结果 103 混入：来自 close 前预取未派发的残留批次，"
      "而非已取消任务的回调")

print("\n全部断言通过。")
