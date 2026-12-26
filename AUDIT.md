# pinmux_gen 设计审计

## 1.2.1 修复记录 · 2026-12-26

已按下文 H1–H10、M1–M6 和三项设计契约修改生成器、目标配置、示例及回归测试。原始审计记录保留在本节之后。旧版可从 [备份](backups/pinmux-1.2.0.zip) 恢复到独立目录，旧复现包用于对照修复前行为。

| 范围 | 修复及验证 |
| --- | --- |
| H1、H8 | 统一物理电源角色，检查目标单元端口、极性和 DS 宽度，补齐 ANA_CELL 的 POC。自定义 VCCIO 的 UPF 和 bump 网络已对照。 |
| H2–H4、保持时序、port_hook | 增加独立的常开域保存控制，按可达模式提供 RTE 模拟或软保持，开漏 TIE1 释放，入口常听。Icarus 验证软保持、隔离及 FPGA，Verilator 通过外部 CSR 的 APB 写入检查 ASIC 模型。 |
| H5、H6 | 按最终信号核查测试时钟与复位的来源和方向，求解并校验优先级，拒绝非法位宽和无解场景。将异或场景的 SDC 值实际送入 RTL 验证。 |
| H7、H9、H10、M1、M2、M4 | 加入工作表结构与公式、有效寄存器字段、球位 Bank、最终名称、坐标和地址门禁。保留同 Bank 合法换球。 |
| M3 | 输出 Innovus 交接检查，要求实际数据库回调，缺失或核对失败时阻断脚本。已用 tclsh 测试成功和失败路径。 |
| M5、M6、展开快照 | 分阶段生成，按受管清单发布、清理和回滚。保存输入、源码和产物摘要。冒烟骨架显示 SKIP。展开后读取独立 IR 副本，派生映射只读。 |

验证记录为 pytest 91 项通过，Ruff 检查及格式检查通过。原工作簿新增环回 BREAKER 后共 25 行 Pad，ASIC 与 FPGA 加 ASIC CSR 严格生成均通过，三组 RDL 逐字节一致。`diff-pkg` 自回读为 0 错误、0 变更。端到端测试 `python -m tests.check_csr_sleep out` 输出 `CSR_SLEEP_PASS`。

**集成边界**。按 [集成说明](INTEGRATION.md) 接线并完成 PMU 时序、实际 POC 和内外排核对。未执行商业 STA、实际布局布线、电源感知仿真或工艺库签核。原型行为和 ASIC 宏的电气特性仍需在各自目标环境中验收。

---

## 以下为修复前的审计记录

2026-12-26 · 本地源码标识 v1.2.0 · 对照 README 与 spec.md

**当前的 `gen --strict` 不能单独作为硬件交付签核依据。** 已复现 10 类高优先级问题和 6 类中优先级问题。优先处理电源、休眠、启动采样和测试时钟。严重度按触发后的影响划分。部分反例需要改变工艺库或 Excel，不能据此推断默认芯片已发生故障。

## 基线和范围

- 检查 `src/pinmux_gen` 的 18 个 Python 文件（8,767 行），核对 11 个测试及辅助文件（6,959 行）、3 个 YAML、输入工作簿和现存 `out/`。审计以当前可读文件为准，无法读取 Git 历史。生成文件以重新编译、比对接口和抽查产物为主，未逐行审查外部工具生成的代码、依赖库或虚拟环境。
- `pytest -p no:cacheprovider -ra` 实测 51 项通过，0 跳过。Ruff 规则检查通过，格式检查提示 23 个文件待格式化。未做自动修复。环境没有 basedpyright，网络限制阻止下载。
- 原始 `input/pinmux_spec.xlsx` 含 24 个 Pad，ASIC 和 FPGA 加 ASIC CSR 的严格生成均失败。规则报告 BANK1_1V8 的 IO 电源地对为 0、BANK_ANA 回到 BANK0_1V8 缺 BREAKER。SSO 计数按 Signal_Class 估算，这里的两只 GPIO 类脚实际均为输入，不能按两只输出确认 SSO 违规（`linter.py:1755–1779`）。重新生成的 29 Pad 示例严格通过，ASIC 与 FPGA 加 ASIC CSR 的三份 RDL 逐字节一致。
- 复现以重新生成的示例为基准，各用例独立修改，输出均在临时目录。下文文件路径默认相对 `src/pinmux_gen/`。括号中的英文名可在配套复现包 `replay/probes.py` 中定位。将 [复现包](pinmux-audit-replay.zip) 解压到临时目录后，从项目根目录执行 `bash /解压目录/replay/run.sh`。脚本打印当前行为并保留临时产物，其中包含预期报错的负例。脚本自身的退出码不代表设计通过。
- 实际执行了 Icarus、Verilator、SystemRDL 编译和项目的 Tcl 测试。UPF、PnR 结论来自脚本文本、端口和 RTL 交叉核对。未运行商业 STA、布局布线、电源感知仿真、真实工艺库或外部 `csr_gen`。

## 高优先级 · 影响硬件行为或交接正确性

### H1　物理电源脚可能被 UPF 接到地（vccio）

将工艺库 `phys_cells.VDDIO_1V8.supply_pins` 改为 `[VCCIO]`，开启 `pg_in_rtl` 和 flip-chip。严格生成成功。针对同一 `PAD_VDDIO_B0`，Innovus 把 bump 分给 `VDDIO_1V8`，UPF 却输出 `connect_supply_net VSS .../u_pad_vddio_b0/VCCIO`。默认库使用 VDDPST，不触发这个反例。

`emitters/upf.py:61–78` 对未知脚名默认选择 core ground，`emitters/pnr.py:130–146` 还参考 Cell_Type。应在物理单元定义中显式绑定每个供电脚的轨道角色，统一派生 UPF、bump 和 SSO 信息。未识别的脚必须阻断生成。

### H2　软件选择的休眠状态在隔离时可能反转（gold）

示例 `PAD_GPIO1_2` 复位为 TIE0。向旁路输入送入软件可写的 HIGHZ 编码 3，拉高 hold，Icarus 测得逻辑 OE=0。同一份 UPF 在下一步拉高 ISO 时，仍对该逻辑 OE 使用 `-clamp_value 1`，对数据 O 使用 0。此时输出会被要求驱动低电平。这里比较的是进入 padring 前的同一信号，已考虑后续 OEN 极性转换。未做带隔离单元的门级仿真。

`emitters/rtl.py:898–918` 根据运行值选择，`elaborator.py:528–571` 根据表中初值固定钳位。另一个实测是 I2C0_SDA 写 TIE1 后 O=OE=1、OD=虚拟 OD=0，`linter.py:1694–1708` 只检查表中 TIE1。应明确断电后允许的状态，选择在 AON 保存最终控制，或限制可写模式并标明独立的断电钳位策略。验收须覆盖写寄存器、hold、ISO 和掉电全过程。

### H3　保持能力取决于复位值和 CSR 工艺，部分 KEEP 实际透传（gold、proto）

- I2C0_SCL 无 RTE，初值 HIGHZ。软件写 KEEP 后拉高 hold，仿真中输出随输入从 0 变 1。示例 ATB 要求 FUNC_HOLD，这只脚的分支同样为空，输出跟随输入从 1 变 0。RDL 虽对 KEEP 写有条件说明，仍提供可写编码。
- FPGA 加 ASIC CSR 时，`PAD_GPIO0_0` 复位要求 KEEP。ASIC 工艺声明 RTE，FPGA IOBUF 没有该脚。生成的 `pad_gpio0_0_pad_hold_en` 仅进入未使用信号汇总，也没有对应软保持。寄存器一致性测试无法证明行为一致。

根因在 `parser.py:608–615`、`elaborator.py:487–496`、`emitters/rtl.py:910–915,997–1006,1334–1341`、`csr_adapter.py:207–213`。应分别建模寄存器布局和目标硬件能力，按软件与 DFT 实际可达的模式分配保持电路。无法实现时，应明确报错或列出原型降级限制。

### H4　Strap 和 MODE_ENTRY 的有效方向未得到保证（strap、formula、gold）

将示例 Strap 脚 `PAD_GPIO0_0` 的 Rst_OE 改成 AUTO。该脚复位功能为双向 GPIO，严格检查通过。按生成的寄存器复位值设置覆写位，再将 IP OE 置 1，仿真得到 `core_oe=1`。外部拉阻因此可能被覆盖。另将同一单元格写成无缓存公式 `=0`，解析后也变成 AUTO。

在未激活 DFT 时，示例 `PAD_MODE_EN` 可通过软件把 IE 关掉，仿真得到 IE=0，进入 DFT 后才恢复到 1。若进入条件依赖该输入，可能无法进入。现有 S3 断言只在 DFT 已激活时检查。

`linter.py:1140–1175,1396–1415`、`emitters/rtl.py:388–399,631–645,881–892,920–978`、`emitters/verify.py:244–252`。应验证复位时的实际 IE、OE、模拟开关组合。双向 Strap 要显式保证 OE=0，入口接收器应在进入前就不受软件关闭影响，或有可验证的顶层保证。

### H5　跨模式角色复用破坏测试时钟直通（clock、override）

在 `04_DftPinMap` 增加一行 `ATB, PAD_UART0_TX, SCAN_IN, dft_scan_clk`。严格生成通过。原 SCAN_CLK 端口现在由 `always_comb` 选择两个 Pad，Manifest 仍声明 `passthrough_to_crg: true`。另一例在 SCAN_CLK 行填写 `IE=0;OE=1`，生成器最终关闭时钟接收并开启输出。

`linter.py:1249–1253,1310–1333` 只统计时钟与复位角色的来源，`emitters/rtl.py:727–731,818–830,954–966` 合并所有输入驱动并允许覆写。应按最终 DFT 端口收集全部来源，时钟和复位要求唯一来源、固定方向，并从同一连接关系生成 `parser.py:937–950` 对应的 Manifest 信息。

### H6　生成的 SDC 可能未激活所选测试模式（xor、wide、bogus）

| SCAN Enable_Expr | 实际结果 |
| --- | --- |
| `scan_a ^ scan_b` | SDC 把两者都设为 1，结果为 0。文件内有告警注释，CLI 的严格生成仍成功。 |
| `dft_scan_mode & 2'b10` | SDC 将输入设为 1，无告警。Python 将常量视为真，RTL 按位与得到 0。 |
| `dft_scan_mode & 1'b2` | 非法二进制字面量通过严格检查，Icarus 编译报语法错误。 |

用前两组 SDC 值驱动生成的旁路，SCAN_OUT 的 OE 都为 0，原始样例为 1。`elaborator.py:230–277,302–379` 依赖极性推测并将失败写入注释，`utils.py:341–378` 与 `linter.py:1481–1529` 对字面量的支持不一致。应统一表达式解析，限制为一位或实现准确位宽语义，求出并验证模式赋值。无解及无法验证的场景不能通过严格门禁。

### H7　解析时丢行或覆盖数据，后续检查无法发现（bank、missing、formula）

在 `05_IoBanks` 追加同名 BANK0_1V8，单独把核心电源改为 VDD_CHANGED。严格生成成功，UPF 中 UART0_TX 的 VDD 已改接该网。把 `04_DftPinMap!B2` 清空但保留 SCAN_CLK 和信号名，整行被丢弃，真值表把原时钟脚标为 UNUSED。无缓存公式影响复位值的例子见 H4。

`parser.py:177–195,284–298,345–366,444–475,498–501` 在校验前写入字典、跳过残缺行，并只读公式缓存。应先验证重复表头、重复主键、非空行缺必填值、关键列公式无缓存等问题，保留原始行列坐标再归一化。

### H8　工艺库缺项时仍能输出断线或被截断的 RTL（emptycell、od、poc、ds）

| 独立改动 | 严格生成后的行为 |
| --- | --- |
| ASIC 的 GPIO_1V8_BI 设置 `module: null` | 多个数字单元未实例化，输入回读被固定为 0。 |
| I2C_1V8_FS 保持 `native_od: true`，删除 `ports.od` | 核心选择原生开漏，padring 丢弃 OD 使能，虚拟开漏也未启用。 |
| PAD_ANA_ONLY_1V8 增加 `bank_net_sinks: {POC: poc_h}` | BANK_ANA 的 Manifest 计入两个接收端，VREF 实例只接了 PAD 和 AIO。 |
| 一位 DS 的 4mA 编码改为 `2'b10` | RDL 的 DS 复位值静默截断为 0。 |

`linter.py:705–828,987–1017`、`emitters/rtl.py:1164–1180,1218–1233,1276–1280,1359–1363`、`csr_adapter.py:33–62`。应按目标和单元类别检查必需端口、显式声明固定开漏能力、校验编码位宽，并逐个核对实例引脚与 POC 接收清单。

### H9　寄存器裁剪可让复用器永久固定，SDC 仍指向消失的端口（sel）

将布局中 FUNC_SEL 的 `warl_require` 改成 `ports.func_sel`。严格生成成功，但 RDL 和核心端口均无 FUNC_SEL，RTL 退回复位常量，QSPI 场景的 SDC 仍引用 `cfg_pad_qspi_clk_func_sel[0..3]`。

`linter.py:201–207,246–251` 只检查模板中存在字段名，`ir.py:411–425` 根据端口裁剪，`emitters/rtl.py:334` 使用常量，`elaborator.py:403–411` 仅看 has_mux。应校验裁剪后的逐 Pad 字段、可写性、位宽和复位来源，并按实际生成端口构造约束。

### H10　封装回读允许跨 Bank 交换已有球号（swap）

在完整 `pkg_pinmap.csv` 中仅互换 BANK0 的 PAD_UART0_TX（A1）与 BANK1 的 PAD_WKUP_RX（C1）的 Ball_No，保留原有 IO_Bank 列。实测 `diff-pkg` 返回 0，输出 `PASS: 0 errors, 2 update(s)`。`pkg_diff.py:129–136,174–233` 只校验行内 Bank 字符串和球号变化，未校验旧球位的 Bank 归属。

按 spec.md §7 的禁止跨 Bank 调换规则，应建立原球号到 Bank 的反查，保留同 Bank 合法交换。新球号若没有归属，单列需要封装规则判断的变更。这个反例证明回读保护范围不足，实际封装能否布线仍由封装设计决定。

## 中优先级 · 生成、验证与发布

| 编号 | 已复现的问题和位置 | 建议验收条件 |
| --- | --- | --- |
| M1 | `pack` 下 GPIO0[0] 与 GPIO0[00] 最终驱动同一位，Verilator 报 MULTIDRIVEN。把 Analog_Sig 设为 `pad_adc_in0_pad_ie` 或配置端口模板为 `cfg_{reg_lower}`，Icarus 报重复声明（collision、badpat）。见 `linter.py:406–618`、`emitters/rtl.py:54–62,175–184,1201–1215`。 | 在每个模块按最终标识符和数值化位索引统一查重，覆盖用户端口、自动端口、内部网和实例。 |
| M2 | flip-chip 将 UART0_TX、RX 设为同一坐标，两只 bump 都生成在 `{6 100}`。另输入 `nan,100` 也写入两个工具的脚本（float、nonfinite）。见 `linter.py:390–403`。 | 仅接受有限数值，按归一化坐标查重并报告两行。 |
| M3 | Innovus 路径中，默认 `pg_in_rtl=false` 的 POC 连接只出现在注释，交错双排仅排序并写 `# row=INNER` 等注释，flip-chip 脚本仅建 bump 和分网（gold、stagger、float）。见 `emitters/pnr.py:62–70,96–111,149–162`。 | 提供实际连接与行约束，或明确输出依赖外部补全，并在交接前校验 POC 网络和内外排。 |
| M4 | 32 位布局设 `in_mux_reg.base_align=5` 得到偏移 0x1E，SystemRDL 展开也返回 30，违反项目自身四字节对齐规则。名称模板用未知占位符 `{signal_lower}` 会抛出未捕获 KeyError（align5、badkey）。见 `parser.py:721–729`、`linter.py:473–482,525–539`。 | 格式化前验证允许的占位符，对所有最终地址检查对齐和区间重叠。 |
| M5 | 同目录先生成示例，再将 I2C0_SDA 从 KEEP 改为 HIGHZ 重生。Manifest 标为无软保持，但目录仍保留带旧摘要的 `pinmux_ret_aon.sv`（reuse）。CLI 顺序写入，外部生成失败时可能留下混合版本。见 `cli.py:150–184`、`emitters/manifest.py:153–162`。 | 暂存后统一发布，按上次清单处理已失效的受管文件，保留用户文件。记录工艺、CSR 工艺、布局、工具构建和产物摘要。 |
| M6 | 只编译并运行 `tb_pinmux_smoke.sv`，没有 DUT 或检查也打印 PASS 并正常退出。见 `emitters/verify.py:315–338`。 | 骨架应明确显示未执行。只有连接 DUT、实际执行断言并通过后才输出 PASS。 |

**已有产物的直接风险。** 使用仓库原始工作簿、当前 ASIC 工艺和默认布局，在独立目录关闭严格模式重生。32 个当前输出中，原 `out/` 仅 3 个字节一致，28 个内容不同，另缺 `verify/pinmux_safety_assertions.sv`。例如旧 UART0_TX 的 DS 为 `[8:6]`，当前为 `[7:6]`。两边记录的工具版本和工作簿摘要相同。无法由这些信息还原旧工艺、布局和构建版本，不能把这次差异直接归因于随机生成。应避免将旧外部 CSR 与新 RTL 混用。

## 需要明确的三项设计契约

1. **软保持采样时序。** `emitters/rtl.py:1071–1096` 在时钟上升沿采样，hold 拉高后选择先前采样值。实测上升沿采到 0 后数据变 1，下一上升沿前拉高 hold，输出从 1 回到 0。若要求保持最后可见值，需要 PMU 采样握手、稳定窗口或匹配要求的保持结构。现有测试 `tests/test_hardware_invariants.py:345–352` 复用了同一采样模型。
2. **port_hook 的使用边界。** `spec.md` §2.4 允许透传壳。仿真同样的 ANA=1、IE=OE=1、PULL=01，rtl_mux 输出 IE=OE=0、PULL=00，port_hook 保留 1、1、01。见 `emitters/rtl.py:791–815`。需明确替换后的模块承担模拟互锁和保持，并对替换网表验收。未获得替换网表，无法判断最终实现。
3. **展开模型的只读保证。** `elaborator.py:51–115,645–653` 冻结外层属性，仍共享可变 IR 和字典。实测修改原始 PAD_GPIO1_2 的 sleep_mode 后，展开对象读到 TIE1，而缓存的静态值仍为 TIE0。当前 CLI 没有主动修改该对象。若作为库使用，建议固定展开快照，并测试嵌套修改不会导致发射器读取不同版本。

## 修复和回归顺序

1. 先把 H1–H6 的实测反例作为验收条件。电源网在 UPF 与 PnR 中须一致。所有可达休眠模式须在隔离前后符合定义。DFT 的 SDC 值须实际驱动 RTL 命中目标模式。
2. 将 H7–H10、M1–M4 的非法输入移到生成前阻断。测试保留合法对照，例如同 Bank 换球、FPGA 合法空单元、单一测试时钟直通。
3. 补齐发布与验证检查。现有 `tests/test_property_invariants.py:356–374` 在 SDC 含告警时跳过模式验证，`tests/test_arch_guardrails.py:70–100` 核对跨目标结构但没有检查物理保持行为。应增加独立的端口行为验证、真实工具约束检查和复用输出目录回归。
