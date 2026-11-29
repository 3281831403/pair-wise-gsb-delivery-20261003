# Canvas 预绑定签名诊断（s / si）

这个目录放的是“能本地跑、不碰网络”的诊断脚本。

## mutable_signature_chain_probe.py

```powershell
python diagnostics/immutable_signature_chain_probe.py
python diagnostics/immutable_signature_chain_probe.py --verbose            # 追加原始事件流水
python diagnostics/immutable_signature_chain_probe.py --embedded-worker    # 追加真 worker 复核
```

- broker `memory://`，backend `cache+memory://`，默认 `task_always_eager=True`；
  只有 `--embedded-worker` 会在本进程内起一个 solo pool 的 worker，用同一个内存 broker 跑。
- 不做任何外部连接，也不修改 celery 源码；所有插桩（`Task.apply`、
  `Backend._errback_arity_greater`、两个 logger）只活在该进程里。
- 每个分支名（`S-mut/...`、`S-imm/...`、`S-err/...`、`S-fid/...`）会在输出里出现两次：
  一次在对应小节的表格中，一次在第 9 节“总执行次数”里。用分支名可以把现象和代码位置对上，
  第 7 节给出分支到源码行的映射。

关键结论先写在 `section_conclusions()`（第 7b 节），每条都点名了它在第 2/4/5/6 节里对应的分支。
