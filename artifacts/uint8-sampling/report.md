# 八位采样编号回卷公开核验报告

- 报告指纹：`8c2a4487f8a07e16`
- 生成时间：2026-12-10T07:29:15.555626+08:00
- 总体状态：**verified**
- 本地连续案例：160/160 已核验；失败 0
- 耗时：3.749 秒；预算 12 秒；预算内：True
- 归档：`evidence.zip`，上限 16 MiB
- 全量有序 UInt8 对模型检查：65536 对

## 三个区域

| 区域 | 含义 | 案例数 |
| --- | --- | ---: |
| `ordinary_small` | 普通小输入 | 149 |
| `max_representable` | 最大可表示值 | 1 |
| `rollover` | 进位回卷 | 10 |

三类状态互斥：有进位优先记为 `rollover`；无进位且读数为 255 记为 `max_representable`；其余无进位结果记为 `ordinary_small`。

## 关键双来路核对

### 读数 0：原始零与恰好回卷

- 组 ID：`reading-0-exact-rollover`；状态：`verified`；可区分：`True`
- 相同机器读数：`[0]`；进位集合：`[False, True]`；原始总量：`[0, 256]`
- 核对说明：同一读数 0 可来自原始 0 + 0（无进位，总量 0），也可来自 246 + 10 = 256（有进位，总量 256，低字节为 0）。

| 来路 | 输入 `a+b` | 机器读数 | 进位 | 原始总量 | 区域 | 状态 |
| --- | --- | --- | ---: | ---: | --- | --- |
| `witness-zero-0-0` (witnesses) | 0 + 0 | 0 (0x00) | 否 | 0 | `ordinary_small` | verified |
| `case-002` (cases) | 246 + 10 | 0 (0x00) | 是 | 256 | `rollover` | verified |

### 读数 4：合法原始四与 250+10 回卷

- 组 ID：`reading-4-prompt-ambiguity`；状态：`verified`；可区分：`True`
- 相同机器读数：`[4]`；进位集合：`[False, True]`；原始总量：`[4, 260]`
- 核对说明：同一读数 4 可来自合法原始值 4 + 0（无进位，总量 4），也可来自 250 + 10 = 260（有进位，总量 260，低字节为 4）。

| 来路 | 输入 `a+b` | 机器读数 | 进位 | 原始总量 | 区域 | 状态 |
| --- | --- | --- | ---: | ---: | --- | --- |
| `witness-raw-four-4-0` (witnesses) | 4 + 0 | 4 (0x04) | 否 | 4 | `ordinary_small` | verified |
| `case-006` (cases) | 250 + 10 | 4 (0x04) | 是 | 260 | `rollover` | verified |

### 读数 17：7+10 与另一组进位来路

- 组 ID：`reading-17-natural-and-wrap`；状态：`verified`；可区分：`True`
- 相同机器读数：`[17]`；进位集合：`[False, True]`；原始总量：`[17, 273]`
- 核对说明：读数 17 的普通来路是提示中的 7 + 10；246 + 27 = 273 则以进位方式得到相同低字节 17。

| 来路 | 输入 `a+b` | 机器读数 | 进位 | 原始总量 | 区域 | 状态 |
| --- | --- | --- | ---: | ---: | --- | --- |
| `case-019` (cases) | 7 + 10 | 17 (0x11) | 否 | 17 | `ordinary_small` | verified |
| `witness-wrap-seventeen-246-27` (witnesses) | 246 + 27 | 17 (0x11) | 是 | 273 | `rollover` | verified |

### 读数 254：高位普通值与最大和回卷

- 组 ID：`reading-254-high-residue`；状态：`verified`；可区分：`True`
- 相同机器读数：`[254]`；进位集合：`[False, True]`；原始总量：`[254, 510]`
- 核对说明：读数 254 可来自 254 + 0；255 + 255 = 510 发生进位后，机器低字节同样是 254。

| 来路 | 输入 `a+b` | 机器读数 | 进位 | 原始总量 | 区域 | 状态 |
| --- | --- | --- | ---: | ---: | --- | --- |
| `witness-raw-residue-254-254-0` (witnesses) | 254 + 0 | 254 (0xFE) | 否 | 254 | `ordinary_small` | verified |
| `witness-max-sum-255-255` (witnesses) | 255 + 255 | 254 (0xFE) | 是 | 510 | `rollover` | verified |

### 读数 255：最大可表示值的边界唯一性

- 组 ID：`reading-255-maximum-unique`；状态：`verified`；可区分：`True`
- 相同机器读数：`[255]`；进位集合：`[False]`；原始总量：`[255]`
- 核对说明：两个 UInt8 相加的进位总量只可能是 256..510，对应低字节 0..254；因此读数 255 只能由无进位的最大可表示结果产生。

| 来路 | 输入 `a+b` | 机器读数 | 进位 | 原始总量 | 区域 | 状态 |
| --- | --- | --- | ---: | ---: | --- | --- |
| `case-001` (cases) | 245 + 10 | 255 (0xFF) | 否 | 255 | `max_representable` | verified |
| `witness-max-byte-255-0` (witnesses) | 255 + 0 | 255 (0xFF) | 否 | 255 | `max_representable` | verified |

## 连续本地案例

| # | 案例 | 输入 | 读数 | 进位 | 总量 | 区域 | 结论 |
| ---: | --- | --- | ---: | ---: | ---: | --- | --- |
| 1 | `case-001` | 245 + 10 | 255 | 否 | 255 | `max_representable` | verified |
| 2 | `case-002` | 246 + 10 | 0 | 是 | 256 | `rollover` | verified |
| 3 | `case-003` | 247 + 10 | 1 | 是 | 257 | `rollover` | verified |
| 4 | `case-004` | 248 + 10 | 2 | 是 | 258 | `rollover` | verified |
| 5 | `case-005` | 249 + 10 | 3 | 是 | 259 | `rollover` | verified |
| 6 | `case-006` | 250 + 10 | 4 | 是 | 260 | `rollover` | verified |
| 7 | `case-007` | 251 + 10 | 5 | 是 | 261 | `rollover` | verified |
| 8 | `case-008` | 252 + 10 | 6 | 是 | 262 | `rollover` | verified |
| 9 | `case-009` | 253 + 10 | 7 | 是 | 263 | `rollover` | verified |
| 10 | `case-010` | 254 + 10 | 8 | 是 | 264 | `rollover` | verified |
| 11 | `case-011` | 255 + 10 | 9 | 是 | 265 | `rollover` | verified |
| 12 | `case-012` | 0 + 10 | 10 | 否 | 10 | `ordinary_small` | verified |
| 13 | `case-013` | 1 + 10 | 11 | 否 | 11 | `ordinary_small` | verified |
| 14 | `case-014` | 2 + 10 | 12 | 否 | 12 | `ordinary_small` | verified |
| 15 | `case-015` | 3 + 10 | 13 | 否 | 13 | `ordinary_small` | verified |
| 16 | `case-016` | 4 + 10 | 14 | 否 | 14 | `ordinary_small` | verified |
| 17 | `case-017` | 5 + 10 | 15 | 否 | 15 | `ordinary_small` | verified |
| 18 | `case-018` | 6 + 10 | 16 | 否 | 16 | `ordinary_small` | verified |
| 19 | `case-019` | 7 + 10 | 17 | 否 | 17 | `ordinary_small` | verified |
| 20 | `case-020` | 8 + 10 | 18 | 否 | 18 | `ordinary_small` | verified |
| 21 | `case-021` | 9 + 10 | 19 | 否 | 19 | `ordinary_small` | verified |
| 22 | `case-022` | 10 + 10 | 20 | 否 | 20 | `ordinary_small` | verified |
| 23 | `case-023` | 11 + 10 | 21 | 否 | 21 | `ordinary_small` | verified |
| 24 | `case-024` | 12 + 10 | 22 | 否 | 22 | `ordinary_small` | verified |
| 25 | `case-025` | 13 + 10 | 23 | 否 | 23 | `ordinary_small` | verified |
| 26 | `case-026` | 14 + 10 | 24 | 否 | 24 | `ordinary_small` | verified |
| 27 | `case-027` | 15 + 10 | 25 | 否 | 25 | `ordinary_small` | verified |
| 28 | `case-028` | 16 + 10 | 26 | 否 | 26 | `ordinary_small` | verified |
| 29 | `case-029` | 17 + 10 | 27 | 否 | 27 | `ordinary_small` | verified |
| 30 | `case-030` | 18 + 10 | 28 | 否 | 28 | `ordinary_small` | verified |
| 31 | `case-031` | 19 + 10 | 29 | 否 | 29 | `ordinary_small` | verified |
| 32 | `case-032` | 20 + 10 | 30 | 否 | 30 | `ordinary_small` | verified |
| 33 | `case-033` | 21 + 10 | 31 | 否 | 31 | `ordinary_small` | verified |
| 34 | `case-034` | 22 + 10 | 32 | 否 | 32 | `ordinary_small` | verified |
| 35 | `case-035` | 23 + 10 | 33 | 否 | 33 | `ordinary_small` | verified |
| 36 | `case-036` | 24 + 10 | 34 | 否 | 34 | `ordinary_small` | verified |
| 37 | `case-037` | 25 + 10 | 35 | 否 | 35 | `ordinary_small` | verified |
| 38 | `case-038` | 26 + 10 | 36 | 否 | 36 | `ordinary_small` | verified |
| 39 | `case-039` | 27 + 10 | 37 | 否 | 37 | `ordinary_small` | verified |
| 40 | `case-040` | 28 + 10 | 38 | 否 | 38 | `ordinary_small` | verified |
| 41 | `case-041` | 29 + 10 | 39 | 否 | 39 | `ordinary_small` | verified |
| 42 | `case-042` | 30 + 10 | 40 | 否 | 40 | `ordinary_small` | verified |
| 43 | `case-043` | 31 + 10 | 41 | 否 | 41 | `ordinary_small` | verified |
| 44 | `case-044` | 32 + 10 | 42 | 否 | 42 | `ordinary_small` | verified |
| 45 | `case-045` | 33 + 10 | 43 | 否 | 43 | `ordinary_small` | verified |
| 46 | `case-046` | 34 + 10 | 44 | 否 | 44 | `ordinary_small` | verified |
| 47 | `case-047` | 35 + 10 | 45 | 否 | 45 | `ordinary_small` | verified |
| 48 | `case-048` | 36 + 10 | 46 | 否 | 46 | `ordinary_small` | verified |
| 49 | `case-049` | 37 + 10 | 47 | 否 | 47 | `ordinary_small` | verified |
| 50 | `case-050` | 38 + 10 | 48 | 否 | 48 | `ordinary_small` | verified |
| 51 | `case-051` | 39 + 10 | 49 | 否 | 49 | `ordinary_small` | verified |
| 52 | `case-052` | 40 + 10 | 50 | 否 | 50 | `ordinary_small` | verified |
| 53 | `case-053` | 41 + 10 | 51 | 否 | 51 | `ordinary_small` | verified |
| 54 | `case-054` | 42 + 10 | 52 | 否 | 52 | `ordinary_small` | verified |
| 55 | `case-055` | 43 + 10 | 53 | 否 | 53 | `ordinary_small` | verified |
| 56 | `case-056` | 44 + 10 | 54 | 否 | 54 | `ordinary_small` | verified |
| 57 | `case-057` | 45 + 10 | 55 | 否 | 55 | `ordinary_small` | verified |
| 58 | `case-058` | 46 + 10 | 56 | 否 | 56 | `ordinary_small` | verified |
| 59 | `case-059` | 47 + 10 | 57 | 否 | 57 | `ordinary_small` | verified |
| 60 | `case-060` | 48 + 10 | 58 | 否 | 58 | `ordinary_small` | verified |
| 61 | `case-061` | 49 + 10 | 59 | 否 | 59 | `ordinary_small` | verified |
| 62 | `case-062` | 50 + 10 | 60 | 否 | 60 | `ordinary_small` | verified |
| 63 | `case-063` | 51 + 10 | 61 | 否 | 61 | `ordinary_small` | verified |
| 64 | `case-064` | 52 + 10 | 62 | 否 | 62 | `ordinary_small` | verified |
| 65 | `case-065` | 53 + 10 | 63 | 否 | 63 | `ordinary_small` | verified |
| 66 | `case-066` | 54 + 10 | 64 | 否 | 64 | `ordinary_small` | verified |
| 67 | `case-067` | 55 + 10 | 65 | 否 | 65 | `ordinary_small` | verified |
| 68 | `case-068` | 56 + 10 | 66 | 否 | 66 | `ordinary_small` | verified |
| 69 | `case-069` | 57 + 10 | 67 | 否 | 67 | `ordinary_small` | verified |
| 70 | `case-070` | 58 + 10 | 68 | 否 | 68 | `ordinary_small` | verified |
| 71 | `case-071` | 59 + 10 | 69 | 否 | 69 | `ordinary_small` | verified |
| 72 | `case-072` | 60 + 10 | 70 | 否 | 70 | `ordinary_small` | verified |
| 73 | `case-073` | 61 + 10 | 71 | 否 | 71 | `ordinary_small` | verified |
| 74 | `case-074` | 62 + 10 | 72 | 否 | 72 | `ordinary_small` | verified |
| 75 | `case-075` | 63 + 10 | 73 | 否 | 73 | `ordinary_small` | verified |
| 76 | `case-076` | 64 + 10 | 74 | 否 | 74 | `ordinary_small` | verified |
| 77 | `case-077` | 65 + 10 | 75 | 否 | 75 | `ordinary_small` | verified |
| 78 | `case-078` | 66 + 10 | 76 | 否 | 76 | `ordinary_small` | verified |
| 79 | `case-079` | 67 + 10 | 77 | 否 | 77 | `ordinary_small` | verified |
| 80 | `case-080` | 68 + 10 | 78 | 否 | 78 | `ordinary_small` | verified |
| 81 | `case-081` | 69 + 10 | 79 | 否 | 79 | `ordinary_small` | verified |
| 82 | `case-082` | 70 + 10 | 80 | 否 | 80 | `ordinary_small` | verified |
| 83 | `case-083` | 71 + 10 | 81 | 否 | 81 | `ordinary_small` | verified |
| 84 | `case-084` | 72 + 10 | 82 | 否 | 82 | `ordinary_small` | verified |
| 85 | `case-085` | 73 + 10 | 83 | 否 | 83 | `ordinary_small` | verified |
| 86 | `case-086` | 74 + 10 | 84 | 否 | 84 | `ordinary_small` | verified |
| 87 | `case-087` | 75 + 10 | 85 | 否 | 85 | `ordinary_small` | verified |
| 88 | `case-088` | 76 + 10 | 86 | 否 | 86 | `ordinary_small` | verified |
| 89 | `case-089` | 77 + 10 | 87 | 否 | 87 | `ordinary_small` | verified |
| 90 | `case-090` | 78 + 10 | 88 | 否 | 88 | `ordinary_small` | verified |
| 91 | `case-091` | 79 + 10 | 89 | 否 | 89 | `ordinary_small` | verified |
| 92 | `case-092` | 80 + 10 | 90 | 否 | 90 | `ordinary_small` | verified |
| 93 | `case-093` | 81 + 10 | 91 | 否 | 91 | `ordinary_small` | verified |
| 94 | `case-094` | 82 + 10 | 92 | 否 | 92 | `ordinary_small` | verified |
| 95 | `case-095` | 83 + 10 | 93 | 否 | 93 | `ordinary_small` | verified |
| 96 | `case-096` | 84 + 10 | 94 | 否 | 94 | `ordinary_small` | verified |
| 97 | `case-097` | 85 + 10 | 95 | 否 | 95 | `ordinary_small` | verified |
| 98 | `case-098` | 86 + 10 | 96 | 否 | 96 | `ordinary_small` | verified |
| 99 | `case-099` | 87 + 10 | 97 | 否 | 97 | `ordinary_small` | verified |
| 100 | `case-100` | 88 + 10 | 98 | 否 | 98 | `ordinary_small` | verified |
| 101 | `case-101` | 89 + 10 | 99 | 否 | 99 | `ordinary_small` | verified |
| 102 | `case-102` | 90 + 10 | 100 | 否 | 100 | `ordinary_small` | verified |
| 103 | `case-103` | 91 + 10 | 101 | 否 | 101 | `ordinary_small` | verified |
| 104 | `case-104` | 92 + 10 | 102 | 否 | 102 | `ordinary_small` | verified |
| 105 | `case-105` | 93 + 10 | 103 | 否 | 103 | `ordinary_small` | verified |
| 106 | `case-106` | 94 + 10 | 104 | 否 | 104 | `ordinary_small` | verified |
| 107 | `case-107` | 95 + 10 | 105 | 否 | 105 | `ordinary_small` | verified |
| 108 | `case-108` | 96 + 10 | 106 | 否 | 106 | `ordinary_small` | verified |
| 109 | `case-109` | 97 + 10 | 107 | 否 | 107 | `ordinary_small` | verified |
| 110 | `case-110` | 98 + 10 | 108 | 否 | 108 | `ordinary_small` | verified |
| 111 | `case-111` | 99 + 10 | 109 | 否 | 109 | `ordinary_small` | verified |
| 112 | `case-112` | 100 + 10 | 110 | 否 | 110 | `ordinary_small` | verified |
| 113 | `case-113` | 101 + 10 | 111 | 否 | 111 | `ordinary_small` | verified |
| 114 | `case-114` | 102 + 10 | 112 | 否 | 112 | `ordinary_small` | verified |
| 115 | `case-115` | 103 + 10 | 113 | 否 | 113 | `ordinary_small` | verified |
| 116 | `case-116` | 104 + 10 | 114 | 否 | 114 | `ordinary_small` | verified |
| 117 | `case-117` | 105 + 10 | 115 | 否 | 115 | `ordinary_small` | verified |
| 118 | `case-118` | 106 + 10 | 116 | 否 | 116 | `ordinary_small` | verified |
| 119 | `case-119` | 107 + 10 | 117 | 否 | 117 | `ordinary_small` | verified |
| 120 | `case-120` | 108 + 10 | 118 | 否 | 118 | `ordinary_small` | verified |
| 121 | `case-121` | 109 + 10 | 119 | 否 | 119 | `ordinary_small` | verified |
| 122 | `case-122` | 110 + 10 | 120 | 否 | 120 | `ordinary_small` | verified |
| 123 | `case-123` | 111 + 10 | 121 | 否 | 121 | `ordinary_small` | verified |
| 124 | `case-124` | 112 + 10 | 122 | 否 | 122 | `ordinary_small` | verified |
| 125 | `case-125` | 113 + 10 | 123 | 否 | 123 | `ordinary_small` | verified |
| 126 | `case-126` | 114 + 10 | 124 | 否 | 124 | `ordinary_small` | verified |
| 127 | `case-127` | 115 + 10 | 125 | 否 | 125 | `ordinary_small` | verified |
| 128 | `case-128` | 116 + 10 | 126 | 否 | 126 | `ordinary_small` | verified |
| 129 | `case-129` | 117 + 10 | 127 | 否 | 127 | `ordinary_small` | verified |
| 130 | `case-130` | 118 + 10 | 128 | 否 | 128 | `ordinary_small` | verified |
| 131 | `case-131` | 119 + 10 | 129 | 否 | 129 | `ordinary_small` | verified |
| 132 | `case-132` | 120 + 10 | 130 | 否 | 130 | `ordinary_small` | verified |
| 133 | `case-133` | 121 + 10 | 131 | 否 | 131 | `ordinary_small` | verified |
| 134 | `case-134` | 122 + 10 | 132 | 否 | 132 | `ordinary_small` | verified |
| 135 | `case-135` | 123 + 10 | 133 | 否 | 133 | `ordinary_small` | verified |
| 136 | `case-136` | 124 + 10 | 134 | 否 | 134 | `ordinary_small` | verified |
| 137 | `case-137` | 125 + 10 | 135 | 否 | 135 | `ordinary_small` | verified |
| 138 | `case-138` | 126 + 10 | 136 | 否 | 136 | `ordinary_small` | verified |
| 139 | `case-139` | 127 + 10 | 137 | 否 | 137 | `ordinary_small` | verified |
| 140 | `case-140` | 128 + 10 | 138 | 否 | 138 | `ordinary_small` | verified |
| 141 | `case-141` | 129 + 10 | 139 | 否 | 139 | `ordinary_small` | verified |
| 142 | `case-142` | 130 + 10 | 140 | 否 | 140 | `ordinary_small` | verified |
| 143 | `case-143` | 131 + 10 | 141 | 否 | 141 | `ordinary_small` | verified |
| 144 | `case-144` | 132 + 10 | 142 | 否 | 142 | `ordinary_small` | verified |
| 145 | `case-145` | 133 + 10 | 143 | 否 | 143 | `ordinary_small` | verified |
| 146 | `case-146` | 134 + 10 | 144 | 否 | 144 | `ordinary_small` | verified |
| 147 | `case-147` | 135 + 10 | 145 | 否 | 145 | `ordinary_small` | verified |
| 148 | `case-148` | 136 + 10 | 146 | 否 | 146 | `ordinary_small` | verified |
| 149 | `case-149` | 137 + 10 | 147 | 否 | 147 | `ordinary_small` | verified |
| 150 | `case-150` | 138 + 10 | 148 | 否 | 148 | `ordinary_small` | verified |
| 151 | `case-151` | 139 + 10 | 149 | 否 | 149 | `ordinary_small` | verified |
| 152 | `case-152` | 140 + 10 | 150 | 否 | 150 | `ordinary_small` | verified |
| 153 | `case-153` | 141 + 10 | 151 | 否 | 151 | `ordinary_small` | verified |
| 154 | `case-154` | 142 + 10 | 152 | 否 | 152 | `ordinary_small` | verified |
| 155 | `case-155` | 143 + 10 | 153 | 否 | 153 | `ordinary_small` | verified |
| 156 | `case-156` | 144 + 10 | 154 | 否 | 154 | `ordinary_small` | verified |
| 157 | `case-157` | 145 + 10 | 155 | 否 | 155 | `ordinary_small` | verified |
| 158 | `case-158` | 146 + 10 | 156 | 否 | 156 | `ordinary_small` | verified |
| 159 | `case-159` | 147 + 10 | 157 | 否 | 157 | `ordinary_small` | verified |
| 160 | `case-160` | 148 + 10 | 158 | 否 | 158 | `ordinary_small` | verified |

## 证明与复现

- 通用 Lean 源文件：`formal/Uint8SamplingWrap.lean`；SHA-256：`c3224c364a1fcfdf6e51c0a55d81f805aa9ed14c96be4fe7c193eae6c455ac66`
- Lean 批量证书：`lean/Certificate.lean`；状态：`verified`；版本：`Lean (version 4.33.1, x86_64-w64-windows-gnu, commit 819816b2e0a3bf405af45ae5c7af2491d8f5bee6, Release)`
- Pantograph 任意输入入口：`verified`

```powershell
python -m uint8_sampling run --cases 160 --output artifacts/uint8-sampling --with-pantograph
python -m pytest tests/test_uint8_sampling.py -q
```
