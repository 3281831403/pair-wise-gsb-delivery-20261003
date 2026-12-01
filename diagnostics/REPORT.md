# Shrine 延迟持久化：`UploadedFile` 保存再恢复的同 ID 替换对照诊断

- 日期：2026-12-02（Asia/Shanghai）
- 环境：Windows x64（`x64-mingw-ucrt`），Ruby `4.0.7`，仓库内 Shrine `3.11.1`（git 快照 `7e9e09e`）
- 诊断脚本：[`delayed_persistence.rb`](delayed_persistence.rb)（可执行 Ruby 脚本，584 行，只新增文件，未改 `lib/`、未启用或修改任何存储版本行为）
- 完整原始记录：[`work/transcript.txt`](work/transcript.txt)（251 行，脚本每次运行重建 `work/`）

## 一、结论（先回答能不能安全保存再恢复）

`UploadedFile#to_json` + `Shrine.uploaded_file(json)` 能**无损地保存和恢复“引用”**：`storage`、`id` 和上传时抽取的 `metadata` 快照原样往返，恢复出的对象能通过同一公开入口打开当前存储对象。

但序列化数据里**没有文件字节、校验和、ETag 或对象版本**。当两个引用共用 `(storage, id)`、且该 ID 下的目标在保存之后被同 ID 替换（原地覆盖或删除后重建）时：

- 旧对象上缓存的 `metadata`（`size=3`、旧文件名）、保存的 JSON 字符串、`UploadedFile#==`（只比 class/id/storage）、`#exists?`、`#url` 全部仍然“看起来一致”，都指向 `abc`；
- 只有走**数据面**的实际调用——重新 `open` 并全量读取、检查实时 `IO#size`/字节哈希、或对比新上传的 metadata——才能发现内容已经变成 `xyzxyz`（3 字节 → 6 字节，SHA-256 完全不同）；
- 已经读了 1 字节的长生命周期流还会出现两种边界行为：原地覆盖时同一句柄从旧偏移读到新内容尾部（拼出 `ayzxyz`）；删除+重建（POSIX/替身语义）时旧流钉在旧对象上，继续读到 `bc`，只有重新打开才看到新内容；
- 应用在删除缺口里收到 `Shrine::FileNotFound` 后，**在同一个已反序列化引用上重试 `#open`**，重建后能直接读到新对象，不需要重新保存或重新反序列化；但缓存 metadata 依旧是旧的。

因此：延迟持久化流程在 **ID 不可复用、存储不对同 key 覆盖**（Shrine 默认用 `SecureRandom.hex` 生成 location，见 `lib/shrine.rb` 的 `generate_uid`）的前提下是安全的；一旦业务显式复用 `location:`/`replace` 或存储侧发生同 ID 替换，“保存再恢复”本身无法识别版本变化，必须靠内容校验和、新 ID 或刷新 metadata 来兜底。

## 二、如何复现

在仓库根目录执行（无需联网、无需 `bundle`，脚本直接加载本仓库 `lib/`）：

```powershell
ruby -Ilib diagnostics/delayed_persistence.rb
```

退出码为 `0`，末尾打印 `DIAGNOSTIC_DONE`。控制台会有一条 `Ignoring json-3.1.0 because its extensions are not built` 的环境警告（预装 gem 目录里的 json 扩展未构建），Ruby 自带默认 json 正常工作，不影响结果；Shrine 自身 logger 被重定向到 `diagnostics/work/shrine-log.txt`。

脚本分四轮/段：

1. **Round 1**：真实 `Shrine::Storage::FileSystem`，上传 `abc`，保留三个物证，再用相同 `location` 覆盖成 `xyzxyz`，按指定顺序做四项检查 + 重试/重开矩阵。
2. **Round 2A**：真实 FileSystem，只删除旧对象再以同 ID 重建，记录 Windows 打开句柄对删除的影响和删除缺口的 `FileNotFound` 与重试。
3. **Round 2B**：脚本内置 `SwapStorage` 本地替身（带调用日志和可交换 buffer），在“一次成功读取与下一次读取之间”交换内容，并确定性复现原地拼接与删除重建钉住旧流两种语义。
4. **Bonus**：用官方可选插件 `refresh_metadata` 验证公开的缓存刷新入口能否消除 metadata 漂移。

## 三、四个“记录载体”各自能记录什么

| 载体 | Shrine 公开入口 | 构造/保存时记录的内容 | 同 ID 替换后能给出什么 |
| --- | --- | --- | --- |
| 构造时保存的属性 | `UploadedFile#id` / `#storage_key` / `#metadata` / `#size`（`lib/shrine/uploaded_file.rb:28`、`:34`、`:37`、`:62`） | 固定的 storage 键、ID，以及上传时抽取的 `filename/size/mime_type` 快照 | 永远停留在 `abc` 时期：`size=3`、`filename="old-abc.txt"`；不随存储变化 |
| 同一进程里的读取流 | `UploadedFile#open`（无 block 返回存储 IO，`:94`）→ `File#read(1)` | 一个真实 `File` 句柄、当前读位置（1）、打开时 fstat 的 size（3） | 原地覆盖后同句柄读到新内容尾部 `yzxyz`、实时 size=6；删除重建语义下可能钉住旧字节 `bc` |
| 重新打开的对象 | `UploadedFile#open { |io| io.read }`（每次调用都 `storage.open(id)`，`:94`） | 一个全新的存储流；引用对象本身的 metadata 不变 | 立即读到当前对象 `xyzxyz`（6B）；block 内 `#size` 委托实时 IO=6，block 结束后 `#size` 回落到缓存 3 |
| 序列化的数据 | `UploadedFile#to_json`（`:212`，即 `data` 哈希 `:222`）与 `Shrine.uploaded_file(json_string)`（`lib/shrine.rb:120`；Attacher 加载走同一入口 `lib/shrine/attacher.rb:304`、`:332`） | 附件列/队列里的精确 JSON 字符串：身份 + 描述；**无字节、无哈希、无版本** | 字符串逐字节不变；延迟解析出的引用带着旧 metadata，却会打开到替换后的当前对象 |

## 四、第一轮：同 ID 原地覆盖（真实 FileSystem）

固定 ID：`delayed-persistence/shared-id.bin`；存储根：`diagnostics/work/round1/public`，`prefix: "store"`，故 URL 为 `/store/delayed-persistence/shared-id.bin`，磁盘路径为 `...\diagnostics\work\round1\public\store\delayed-persistence\shared-id.bin`。

### 4.1 上传 `abc` 后保留的三样东西

实际调用：`uploader1.upload(source_io("abc", "old-abc.txt"), location: ID1)`（`Shrine#upload` 的 `location:` 是公开的固定位置入口，`lib/shrine.rb:208`、`get_location` 在 `lib/shrine.rb:303`；`UploadedFile#replace` 也用同一机制）。

- **附件序列化值**（完整原文）：

  ```json
  {"id":"delayed-persistence/shared-id.bin","storage":"diag_fs1","metadata":{"filename":"old-abc.txt","size":3,"mime_type":null}}
  ```

  其 SHA-256 为 `065385ce33b4f68f01934308a8e67370da74ea019761878d9ca18fabc515aa16`。
- **已读一个字节的打开对象**：`opener1 = old1.open` 返回 `File`（路径即上面的磁盘文件），`opener1.read(1)` 得到 `"a"`（1B，SHA-256 前缀 `ca978112ca1bbdca`），随后 `pos=1`、`size=3`；`old1.opened? => true`，`old1.to_io == opener1 => true`。
- **只有描述的引用**：`desc1 = Shrine.uploaded_file(saved_json_1)`（替换前恢复）。它是与 `old1` 不同的对象（`object_id` 不同），但 `desc1 == old1 => true`（Shrine 的相等性只比较 `class + id + storage_key`，`lib/shrine/uploaded_file.rb:228`），`desc1.opened? => false`，metadata 与原值相同。

构造属性记录的 metadata 为 `{"filename"=>"old-abc.txt", "size"=>3, "mime_type"=>nil}`，此时 `old1.size => 3`（无 `@io`，走 metadata 回退，`lib/shrine/uploaded_file.rb:62`）。磁盘初态：`"abc"`，3 字节，SHA-256 `ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad`；`fs1.exists?(id) => true`。

### 4.2 以相同 ID 替换成 `xyzxyz`

调用：`new1 = uploader1.upload(source_io("xyzxyz", "new-xyzxyz.txt"), location: ID1)`。FileSystem 的 `upload` 直接 `IO.copy_stream(io, path!(id))` 截断重写同一一个路径（`lib/shrine/storage/file_system.rb:50`、`:54`）。

实际结果：

- 磁盘内容：`"xyzxyz"`，6 字节，SHA-256 `2730e8a5f0b535aaeb0a065c5100502c629cbf2050f0719a4049e6c07f1692cd`，`File.size => 6`。
- 新引用 metadata：`{"filename"=>"new-xyzxyz.txt","size"=>6,"mime_type"=>nil}`；新 JSON 中 `size` 已是 6、文件名已换。
- 旧对象与描述引用的 metadata 仍是 `old-abc.txt / size 3`；保留的 `saved_json_1` 与 `old1.to_json` 逐字节相同（`true`）。
- `new1 == old1 => true`；`new1.url == old1.url => true`（仍是 `/store/delayed-persistence/shared-id.bin`）。

### 4.3 按指定顺序的四项检查（实际取得的长度与 metadata）

| 顺序 | 检查动作（实际调用） | 取得字节 / 长度 | 同时读到的 metadata/大小 |
| --- | --- | --- | --- |
| ① 打开者继续读 | `opener1.read`（同一 `File` 句柄，位置 1） | `"yzxyz"`，**5B**，SHA 前缀 `625f723dd38ad113`；读後 `pos=6`、句柄实时 `size=6` | `old1.size`（流开着，委托 `@io.size`）= **6**；`old1.metadata["size"]`（缓存）= **3** |
| ① 附加字节事实 | `opener1.rewind; opener1.read` | `"xyzxyz"`，6B，SHA 与新文件一致 | 同一久开句柄 rewind 后读到的是被重写后的完整新内容 |
| ① 拼接风险 | 应用若把首字节与后续拼接：`first_byte_1 + tail1` | `"ayzxyz"`，6B，SHA `595895eb713ce0e2…` | 这是“旧首字节 + 新内容尾部”的缝合数据，任何一方都不是原始对象 |
| ② 重新打开旧引用 | `desc1.open { \|io\| io.read }` | `"xyzxyz"`，**6B**，SHA `2730e8a5…` | block 内 `desc1.size => 6`（实时 IO），`desc1.metadata["size"] => 3`；block 结束自动关闭后 `desc1.opened? => false`、`desc1.size => 3`；metadata 原样 |
| ③ 新引用 | `new1.open { \|io\| io.read }` | `"xyzxyz"`，**6B**，与磁盘字节相等 `true` | `new1.size => 6`，metadata `size=6 / new-xyzxyz.txt` |
| ④ 延迟解析保存值 | 替换**之后**才 `delayed1 = Shrine.uploaded_file(saved_json_1)`，再 `delayed1.open { \|io\| io.read }` | 全量读到 `"xyzxyz"`，**6B**（缓存 metadata 写的是 3，实际 3 vs 6） | `delayed1.metadata` 仍是 `old-abc.txt / size 3`；打开前 `delayed1.size => 3` |
| ④ 定长读取陷阱 | `delayed1.open { \|io\| io.read(delayed1.metadata["size"].to_i) }` | 读到新内容前 3 字节 `"xyz"`，**3B**，SHA `3608bca1e44ea6c4…` | 长度恰好等于缓存 `size=3`，**长度校验通过**；但 `sha256("xyz") == sha256("abc") => false`；全量读哈希 `== sha256("abc") => false`、`== sha256("xyzxyz") => true` |

这一组字节直接说明：**同 ID 内容变了，数据面调用（全量读、哈希、实时 size、新 metadata）能发现；只看缓存属性、序列化字符串、相等性、URL、存在性，或按旧 size 定长读，都发现不了。**

### 4.4 第一轮里应用重试 / 重新打开对已有引用的影响（Round 1b）

用另一个从同一保存 JSON 恢复的 `retry1`：

- `retry1.read(3)` → `"xyz"`（3B）；紧接着 `retry1.read`（无参）→ 仍是 `"xyz"`（3B）——两次 `#read` 用的是同一个 memoized 流（私有 `io` 方法 `@io ||= _open`，`lib/shrine/uploaded_file.rb:264`），第二次是在同一 `File` 的位置 3 继续读，**不会重新打开存储**。
- `retry1.rewind; retry1.read` → `"xyzxyz"`（6B）：rewind 重播同一句柄，而该句柄指向被原地重写的同一文件，所以读到新内容全文。
- 显式重开：`io_a = retry1.open` 并读 1 字节；再 `io_b = retry1.open`。脚本打印两次 IO 的 `object_id`（二者不同），第二次 `#open` 先关闭旧 `@io`（`io_a.closed? => true`）并调用 `storage.open(id)` 建全新流；`io_b.read` → `"xyzxyz"` 6B。

即：**“重试”的写法决定结果**——基于 `#read` 的重试复用缓存流（位置/EOF 语义延续），基于 `#open` 的重试一定拿到当前存储的新流。

## 五、第二轮：只删旧对象再重建 + 本地替身交换

### 5.1 真实 FileSystem 删除/重建（含 Windows 句柄约束，Round 2A）

ID：`round2/asset.bin`；根 `diagnostics/work/round2/public`。先上传 `abc`（`round2-old.txt`），`opener2 = old2.open` 后 `read(1) => "a"`，`pos=1 / size=3`，`fs2.exists? => true`。

在流仍打开时执行公开存储入口 `fs2.delete(ID2)`（等价于 `old2.delete`，`lib/shrine/uploaded_file.rb` 的 `#delete` 委托 `storage.delete(id)`；FileSystem `delete` 见 `lib/shrine/storage/file_system.rb:85`，只兜底 `Errno::ENOENT`）：

- 实际抛出：`Errno::EACCES: Permission denied @ apply2files - F:\...\diagnostics\work\round2\public\store\round2\asset.bin`。这是 Windows 上打开的读句柄阻止删除（与探针实验一致）。
- 删除失败后 `opener2.read` 继续得到 `"bc"`（2B，SHA `1e0bbd6c686ba050…`），`pos=3 / size=3`——文件根本没被删，句柄正常读完旧内容剩余部分。
- 应用调用 `old2.close`（公开 `UploadedFile#close`，关闭 IO 并把 `@io` 置 nil，`lib/shrine/uploaded_file.rb:173`）后**重试删除**：`OK`；`fs2.exists?(ID2) => false`、磁盘路径 `File.exist? => false`，FileSystem 的 `clean` 把空的 `store/round2` 目录一并移除（诊断输出 `empty nested dir removed ... (true = gone) true`）。
- 删除缺口里用保存 JSON 恢复的 `gap2`：`gap2.exists? => false`；`gap2.open { |io| io.read }` 抛出 `Shrine::FileNotFound: file "round2/asset.bin" not found on storage`（FileSystem `open` 把 `Errno::ENOENT` 转成 Shrine 公开异常，`lib/shrine/storage/file_system.rb:62`）。
- 以同 ID 重建：`uploader2.upload(source_io("xyzxyz", "round2-new.txt"), location: ID2)`，`path!` 自动 `mkdir_p` 重建目录；磁盘为 `"xyzxyz"` 6B；`new2.metadata => {"filename":"round2-new.txt","size":6,...}`。
- **同一 `gap2` 对象（缺口里失败过的那个引用）重试** `gap2.open { |io| io.read }` → `"xyzxyz"` 6B；`gap2.metadata` 仍是 `round2-old.txt / size 3`，block 结束后 `gap2.size => 3`。
- 描述引用 `desc2` 重开 → `"xyzxyz"` 6B；最初的 `old2`（T0 对象）重开 → `"xyzxyz"` 6B；二者 metadata 均未刷新。

这一段记录了两种应用行为的真实影响：删除操作本身可能因平台句柄占用失败（需要先关流再重试删除）；读取侧的 `FileNotFound` 可以在**原引用对象上**重试 `#open` 恢复，引用与序列化值都不用改。

### 5.2 本地替身：在一次成功读取与下一次读取之间交换内容（Round 2B）

`SwapStorage`（脚本内定义，鸭子类型实现 Shrine 存储接口 `upload/open/exists?/delete/url`，注册为 `Shrine.storages[:diag_swap]`）用 `SwapBuffer` 持有字节、`SwapStream` 按位置读穿 buffer，并把每次存储/流调用写入事件日志。它不修改 Shrine 任何代码；所有引用仍通过 `Shrine.new(:diag_swap).upload(..., location:)` 与 `Shrine.uploaded_file(json)` 这两个公开入口产生。

**(a) 读边界交换（对应“另一份在替换后才反序列化/读取”）**，ID `swap/read-boundary`：

1. `sw_ref.open { |io| io.read }`（恢复自 `sw_old.to_json`）→ `"abc"`，3B（成功读取 #1）；
2. 两次读取之间调用 `swap.swap_content!("swap/read-boundary", "xyzxyz")`（同一 buffer 对象被改写，等价原地覆盖）；
3. 同一引用再次 `sw_ref.open { |io| io.read }` → `"xyzxyz"`，6B；`sw_ref.metadata` 仍 `swap-old.txt / size 3`，保存的 `sw_json` 不变。

**(b) 长流字节边界交换（确定性复现第一轮的缝合）**，ID `swap/stream-stitch`：`live = sw_stream_ref.open`；`live.read(1) => "a"`；交换为 `xyzxyz` 后，同一 `SwapStream#read` 从位置 1 读当前 buffer → `"yzxyz"` 5B；`live.size => 6`；`rewind` 后读 → `"xyzxyz"` 6B。

**(c) 只删旧对象再重建、旧流钉住旧对象**，ID `swap/recreate-pin`：`pinned = sw_pin_ref.open; pinned.read(1) => "a"`；`swap.delete(ID)`（事件 `existed=true`）；缺口里 `gap_swap.open` → `Shrine::FileNotFound: file "swap/recreate-pin" not found on storage`；随后经公开上传入口重建（`SwapStorage#upload` 放入**全新 `SwapBuffer`**）。此时旧 `pinned` 流仍持有打开时的旧 buffer：`pinned.read => "bc"` 2B、`pinned.size => 3`；而 `sw_pin_ref.open` 新流 → `"xyzxyz"` 6B；同一 `gap_swap` 重试 `#open` → `"xyzxyz"` 6B，其 metadata 仍是 `swap-pin.txt / size 3`。

替身记录的实际调用轨迹（完整 21 行见 `work/transcript.txt` 的 `ROUND 2B CALL TRACE`）关键序列：

```text
call SwapStorage#upload        id=swap/read-boundary   stored="abc"(3B)
call SwapStorage#open          id=swap/read-boundary   buffer_bytes=3
       stream.read ... chunk="abc"(3B) pos_now=3 buffer_size_now=3
call SwapStorage#swap_content! id=swap/read-boundary   now="xyzxyz"(6B) [same buffer object]
call SwapStorage#open          id=swap/read-boundary   buffer_bytes=6
       stream.read ... chunk="xyzxyz"(6B) pos_now=6 buffer_size_now=6
...
call SwapStorage#delete        id=swap/recreate-pin    existed=true
call SwapStorage#open          id=swap/recreate-pin    -> no buffer, raising Shrine::FileNotFound
call SwapStorage#upload        id=swap/recreate-pin    stored="xyzxyz"(6B)
       stream.read id=swap/recreate-pin  requested=all  chunk="bc"(2B) pos_now=3 buffer_size_now=3   # 旧流钉在旧 buffer
call SwapStorage#open          id=swap/recreate-pin    buffer_bytes=6
       stream.read ... chunk="xyzxyz"(6B) ...                                                          # 新重开看到重建对象
```

替身的价值是把两种存储替换语义做成可重复的本地对照：`swap_content!` 模拟 FileSystem/S3 同 key 原地写后“同句柄/新 open 都看到新字节”（但偏移会造成缝合）；`delete`+`upload` 换新 buffer 模拟 POSIX unlink+create 或对象存储同 key PUT 时“已打开流可能钉住旧对象、新 open 看到新对象”。真实 S3 适配器的懒下载/范围读行为会随 `down` 流式实现略有差异，但 Shrine 层的 metadata 缓存、`@io` memoization 与 `open` 委托语义与本对照完全一致。

### 5.3 官方刷新入口的对照（Bonus）

加载并 `Shrine.plugin(:refresh_metadata)` 后，对第一轮那个带着旧 JSON 的 `refresh_ref` 调用公开方法 `refresh_metadata!`（`lib/shrine/plugins/refresh_metadata.rb:8`）：metadata 从 `{"filename":"old-abc.txt","size":3,...}` 变为 `{"filename":"old-abc.txt","size":6,...}`，随后读取为 `"xyzxyz"` 6B。它通过重新打开流并从实时 IO 重抽 size 来消除**大小描述**的陈旧；但文件名仍取自旧 metadata，且核心 metadata 不做内容哈希/版本校验——所以“刷新 metadata”不等于“确认内容是保存时那份”。

## 六、哪些观察能发现同 ID 变了，哪些只是 cache 尚未刷新

| 观察 / 调用 | 本次实际值 | 能否发现内容变更 | 机制解释 |
| --- | --- | --- | --- |
| 新 `#open` 后全量 `read` 的字节与长度 | `abc`/3B → `xyzxyz`/6B | **能（最直接）** | 每次 `#open` 都委托 `storage.open(id)` 取当前对象 |
| 读取字节的 SHA-256 | `ba7816bf…` → `2730e8a5…` | **能（最强，且能防伪）** | 内容身份；脚本用它证明延迟恢复读到的不是保存时字节 |
| 久开句柄的后续读 / `IO#size` | 原地覆盖：`yzxyz`/5、size 3→6 | **能（数据面）** | 句柄 fstat 反映当前文件大小；但消费者若只读首字节或按旧长度截断就会漏掉 |
| 新上传引用的 metadata | `size=6, new-xyzxyz.txt` | **能（需拿到新引用或重抽）** | 上传时 `extract_metadata` 从新 IO 重新抽取（`lib/shrine.rb` `extract_metadata`） |
| `refresh_metadata!` 后的 metadata | size 3→6 | **能刷新大小描述** | 可选插件重抽实时 IO；不校验哈希、不更新内容身份 |
| 旧/延迟引用的 `metadata`、`#size`（未开流） | 恒为 `size=3, old-abc.txt` | **不能** | `@metadata` 仅在 `initialize` 时从数据哈希赋值一次（`uploaded_file.rb:37-44`），核心无刷新 |
| 保存的序列化 JSON 字符串 | 替换前后逐字节相同（sha `065385ce…`） | **不能** | 只含 id/storage/metadata 描述，不含字节或版本 |
| `UploadedFile#==` / `eql?` / `hash` | `new1 == old1 => true` | **不能** | 相等性只看 `class、id、storage_key`（`uploaded_file.rb:228-235`） |
| `#exists?` | 替换/重建后均 `true` | **不能** | 只判断 key 是否存在，不比较内容 |
| `#url` | 前后同为 `/store/delayed-persistence/shared-id.bin` | **不能** | URL 由 storage + id 拼出，与内容无关 |
| 按缓存 `metadata["size"]=3` 定长读 | 得到 `"xyz"`，长度 3 校验通过 | **不能（长度层面）** | 新内容前 3 字节恰好也是 3 字节；只有哈希/全量长度比对能识破 |
| 删除重建场景下的旧长流 | 继续读到 `bc`/size 3（替身与 POSIX 语义） | **不能（旧流视角）** | 流绑定打开时的旧 buffer/inode；必须重新 `#open` |

“看起来一致”的根因是两层缓存：**metadata 缓存**（构造时快照，核心不刷新）和 **IO 缓存**（`UploadedFile` 私有 `io` 的 `@io ||= _open`，`uploaded_file.rb:264`；`#read/#rewind/#eof?` 都委托它）。`#open` 是唯一显式废弃并重建该流的公开入口。

## 七、两种情况下“应用重试 / 重新打开”对已有引用的影响

**情况 A：同 ID 原地覆盖（Round 1 / 1b）**

- 对已有引用调用 `#open`（带 block 或无 block）：关闭旧 `@io`、向存储请求新流，立刻读到替换后的 `xyzxyz`；引用对象的 `id/storage/metadata` 不变，metadata 仍陈旧。
- 对已有引用调用 `#read`：首次惰性打开并 memoize；之后在同一流上推进位置，EOF 后返回 `""`，`#rewind` 重播同一句柄。原地覆盖下 rewind 会读到新文件全文；若跨替换继续顺序读，会得到偏移缝合的字节（`a` + `yzxyz`）。
- 应用层重试（例如校验失败后）只要改成“重新 `#open` + 全量读 + 校验”，同一引用即可拿到新内容；无需重新反序列化 JSON。

**情况 B：只删旧对象再重建（Round 2A / 2B）**

- Windows + FileSystem：文件仍被打开时 `delete` 直接 `Errno::EACCES`；应用必须先 `UploadedFile#close`（或让流对象关闭）再删除/替换，删除重试才成功。
- 删除缺口期间任何 `#open` 都得到 `Shrine::FileNotFound`；`#exists?` 为 `false`。重建后，**同一个已反序列化引用**重试 `#open` 即成功读到新对象（真实 FS 与替身各验证一次），序列化值和引用对象都可继续使用。
- 已打开的旧流在删除+重建语义下可能继续提供旧字节（真实 POSIX 句柄钉住 unlinked inode；替身用旧 `SwapBuffer` 复现：读到 `bc`、size 仍 3）；此时“重试读”若复用旧流不会看到重建，必须显式重新 `#open`。
- 无论 A/B，重试都不会自动刷新 `metadata`；需要描述保鲜要显式调用 `refresh_metadata!`（可选插件）或重新上传得到新 `UploadedFile`/新序列化值。

## 八、对延迟持久化流程的工程判定与建议

1. **引用往返是安全的**：把 `UploadedFile#to_json` 存入数据库列/任务载荷、之后用 `Shrine.uploaded_file(json)`（或 `Attacher#load_data` 同一路径）恢复，在 Shrine 公开契约内完全可行，字段不丢。
2. **内容同一性不被序列化保证**：保存时应在附件 metadata 或任务载荷里额外记录内容校验和（如 SHA-256）与字节数；恢复后用“新 `#open` 全量读取 + 哈希/长度校验”确认仍是保存时那份。本诊断里按旧 `size` 定长读会把 `xyz` 误当合法的 3 字节结果。
3. **避免同 ID 复用承载可变内容**：优先沿用 Shrine 默认随机 location（`SecureRandom.hex`），替换内容走**新 ID + 新序列化值**（相当于重新上传）；显式 `location:`/`UploadedFile#replace` 是同 ID 覆盖入口，使用前要确认下游延迟引用的版本语义。
4. **重试规范**：读取/校验失败后的重试应重新 `open` 并全量读，不要复用 `#read` memoized 的长流；对 `Shrine::FileNotFound` 可在同一引用上重试 `#open`（等待重建），但要对持续缺失做退避/失败处理。
5. **平台注意**：Windows 本地 FileSystem 下打开的文件阻止删除（`EACCES`），清理/替换流程要先关流；原地覆盖虽被允许，但跨替换的长流有字节缝合风险。
6. **metadata 刷新可选**：若业务依赖 `size/filename` 等描述，可启用 `refresh_metadata` 或 `restore_cached_data` 插件在加载时重抽；但它只刷新描述，内容身份仍需哈希或不可变 ID 保证。

## 九、关键源码入口（本诊断只读取/调用，未修改）

- `lib/shrine/uploaded_file.rb:37` — `initialize` 从数据哈希一次性赋 `id/storage_key/metadata`，并要求 storage 已注册。
- `lib/shrine/uploaded_file.rb:62` — `size`：`(@io && @io.size) || metadata["size"]`（开流时用实时 IO，否则用缓存）。
- `lib/shrine/uploaded_file.rb:94` — `open`：关闭旧 `@io` 并 `_open`（即 `storage.open(id)`）；block 形式结束自动关闭并清空 `@io`。
- `lib/shrine/uploaded_file.rb:155` / `:264` — `read` 委托私有 `io`，而 `io` 是 `@io ||= _open` 的 memoized 流。
- `lib/shrine/uploaded_file.rb:212` / `:222` — `to_json`/`data`：序列化仅含 `id、storage、metadata`。
- `lib/shrine/uploaded_file.rb:228` — `==` 只比较同类、`id`、`storage_key`。
- `lib/shrine.rb:120` — `Shrine.uploaded_file(String)`：`JSON.parse` 后构造 `UploadedFile`，是延迟恢复的公开入口。
- `lib/shrine.rb:208` / `:303` — `Shrine#upload` 与 `get_location`：`location:` 可强制固定 ID（本对照用来制造同 ID 替换）。
- `lib/shrine/storage/file_system.rb:50` / `:62` / `:85` — `upload` 直接拷写到路径（截断覆盖）、`open` 把 `ENOENT` 转 `Shrine::FileNotFound`、`delete` 仅吞 `ENOENT`（Windows 占用错误会原样抛出）。
- `lib/shrine/attacher.rb:304` / `:332` — ORM/附件加载反序列化最终也走 `Shrine.uploaded_file`，与本脚本的延迟恢复路径一致。

> 复跑后若数值因环境变化不同，以 [`work/transcript.txt`](work/transcript.txt) 中当次实际输出为准；脚本对所有关键结果都打印了 `inspect` 字节、长度与 SHA-256 前缀。
