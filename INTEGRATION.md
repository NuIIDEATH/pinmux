# pinmux_gen 1.2.1 集成说明

本次交付沿用 ASIC 的 `out/`，FPGA 使用 `out-fpga/`。两者都采用 `config/reg_layout.yaml` 和 ASIC 寄存器布局。原工作簿的 24 行及球号保留，W 边末尾增加无球号的 `PAD_BRK_A0`，用于 BANK_ANA 和 BANK0_1V8 的环回边界。封装和版图负责人仍需核对实际位置及可用间距。BANK1 的两个 GPIO 类输入不计入 SSO 输出数，供电完整性另由物理设计确认。

## 常开域接线

查看每个目标清单的 `padring.aon_stage.connections`。列出的每只 Pad 都要经过 `pinmux_ret_aon`。顶层按以下顺序连接。

```text
pinmux_core → dft_pad_bypass → 域出口隔离单元 → pinmux_ret_aon → padring
                                      ↑                ↑
                             pd_main_iso_en     pmu_save_main
```

- 仅对带 `isolate` 的跨域通路插入 UPF 指定的隔离。保持模块由常开电源供电，`rst_n` 接常开域 POR，不能接被关断域的复位。保留 `clk` 端口以兼容原接口，锁存器由使能电平控制。
- 对清单中每个 `control_fields` 后缀，把旁路的 `<pad>_pad_<后缀>` 接到 `<pad>_in_<后缀>`，再把 `<pad>_out_<后缀>` 接到 padring 的同名控制端。Pad 回读 `pad_c` 保持原路径。
- `hold_input` 连接到 `aon_hold_input`。若存在 `aon_hold_output`，再将其接到 padring 的 `<pad>_pad_hold_en`。例如 `pad_gpio0_0_pad_hold_en` 接到 `pad_gpio0_0_in_hold_en`，`pad_gpio0_0_out_hold_en` 再接到 IO 包装器。FPGA 无物理 RTE 时由该常开模块模拟保持。软保持用 `<pad>_soft_hold_en`，无需额外连接 IO 宏。
- 双向 Strap 在复位时必须显式设 `Rst_OE=0`。常开域 POR 期间，`pinmux_ret_aon` 按每颗引脚的静态复位电气配置保持 `pull`/`ds`/`smt`/`sr`（`Rst_Ana_En=1` 脚保持 `ana_en=1` 且 `ie=oe=pull=0`；Strap 和模式入口保持 `ie=1`），其余输出使能清零。MODE_ENTRY 在功能模式也强制接收，软件无法关闭。
- 任何复用功能声明为开漏时，休眠 TIE1 都释放总线，需板上拉阻提供高电平。表中直接设置该组合仍触发严格检查告警。

### PMU 时序

1. 退出测试模式，完成 CSR 写入，稳定功能信号。保持期间不要切换模式、改写配置或复位常开域。
2. 拉高 `Hold_Ctrl`。KEEP 和未借用脚的 FUNC_HOLD 在保持使能有效时锁存最后可见状态，或交给物理 RTE。等待数据和控制稳定。
3. 拉高独立的 `pmu_save_<域名>`，例如 MAIN 或 PD_MAIN 对应 `pmu_save_main`。等待锁存器关闭，再拉高 ISO，最后断电。ISO 只作用于常开模块之前的信号，普通控制钳 0，保持控制钳 1。
4. 唤醒时先恢复电源、复位和配置。源端稳定后依次解除 ISO、save 和 hold。扫描测试须在上电且 save 和 ISO 均无效时执行。
5. 顶层 STA 需按实际库对所有关闭和打开锁存器的边沿检查建立、保持及最小脉宽，验证跨域控制与恢复顺序。生成器不指定工艺相关延迟。没有 Hold_Ctrl 的可关断域引脚不提供自动掉电保存，集成前检查 UPF 中的未隔离提示。

## 工艺、输入和测试模式

- PG、POC 等物理单元通过 `supply_roles` 显式声明每个 `supply_pins` 的角色。PG 单元只能对应一种电源轨。例如 `supply_pins: [VCCIO]` 对应 `supply_roles: {VCCIO: io_vdd}`。可用角色为 `io_vdd`、`io_vss`、`core_vdd`、`core_vss`。
- 七张输入表使用字面值。公式即使有缓存也需先转成值。保留原始表头，避免重复键、残缺行和非规范总线索引。Flip-chip 的已绑定 bump 坐标必须有限且唯一。
- Enable_Expr 允许标量信号、括号、逻辑与按位布尔运算及已知的一位 0/1 常量。生成器为功能场景关闭全部模式，为测试场景激活目标并关闭更高优先级模式。每个场景搜索最多 100000 个节点，遇到无解、无法解析或超出预算时停止生成。
- `port_hook` 保留低功耗逻辑、模拟互锁与入口保护。测试接管仍需在网表实现。替换后须按测试真值表检查连接和优先级，复验 S1–S4。未替换的壳只检查 S1–S3。
- `diff-pkg` 拒绝把已知球位换到另一个 Bank。全新球号没有历史 Bank 归属，输出中会提示封装团队复核。

## Innovus 交接

`chip.io` 描述 IO 顺序，`innovus_bump.tcl` 创建和分配 bump。项目端须补齐非 RTL 物理单元的创建、PG 和 POC 接线，以及交错双排的行距、偏移和放置约束。布置完成后，在已载入设计的 Innovus 环境中提供 `pinmux_verify {kind args}`，再执行 `source out/pnr/innovus_check.tcl`。

| 回调参数 | 从实际数据库核对的条件 |
| --- | --- |
| `cell instance master` | 实例存在且绑定指定库单元 |
| `net instance/pin net_name` | 指定物理单元与信号/模拟 IO 单元的供电脚、POC 驱动端和每个接收端实际接到目标网，分层网名按电气连通性解析 |
| `row instance side row order` | 边、内外排、环顺序及项目规定的排距和偏移均正确 |
| `bump bump_name net_name x y` | `flip_chip` 模式下已绑定 bump 实例、对应信号/供电网及坐标 `(x, y)` 均正确 |

每次核对成功才返回整数 1。缺少回调、返回其他值或数据库查询报错都会中止检查。仓库中的 Tcl 测试验证此接口的成功与失败路径，实际库、排距和数据库访问由项目提供。

## 生成、校验与恢复

```bash
export CSR_GEN_PATH="$PWD/../csr_gen"
pinmux_gen gen --strict --spec input/pinmux_spec.xlsx --tech config/pad_tech_asic.yaml --reg-layout config/reg_layout.yaml --run-csr --out out
pinmux_gen gen --strict --spec input/pinmux_spec.xlsx --tech config/pad_tech_fpga.yaml --csr-tech config/pad_tech_asic.yaml --reg-layout config/reg_layout.yaml --out out-fpga
python -m tests.check_csr_sleep out
pytest -p no:cacheprovider -ra
ruff check src tests
ruff format --check src tests
```

- `gen` 在临时目录完成发射和外部 CSR 生成。首次发布到新目录时整体改名，已有目录则逐文件替换，发生异常时回滚。避免并发写入或发布期间读取，进程被强制杀死或断电时不提供事务保证。
- `.pinmux-files.json` 记录所有受管文件的摘要。失效文件按目标清理，保留无关文件，已修改的受管文件会阻止覆盖。局部生成会使旧清单失效。如果输入或工具已变且保留其他目标会混用版本，应全量生成或使用独立目录。要保留外部 CSR 成品，全量生成时需带 `--run-csr`。
- `manifest/pinmux_manifest.yaml` 中的 `provenance` 记录工作簿、物理工艺、CSR 工艺、布局、生成器源码和产物的 SHA-256。清单自身由受管文件索引覆盖。旧版本保存在 `backups/pinmux-1.2.0.zip`，恢复时解压到独立目录。
- `tb_pinmux_smoke.sv` 是空骨架，运行打印 SKIP。端到端测试使用仓库示例的 MAIN_NS 地址 0x08，实际写入四种休眠编码并观察 ASIC Pad 模型的 OEN、I、RTE。测试台显式模拟隔离和源域复位。仅对外部 PeakRDL 文件的结构体分成员赋值应用 MULTIDRIVEN 豁免，先检查赋值次数。该测试不验证真实 IO 宏的 RTE 电路或电源感知门级行为。
