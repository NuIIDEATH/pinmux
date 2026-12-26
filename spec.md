# SoC Pinmux 生成器（`pinmux_gen`）架构设计文档

| 属性 | 说明 |
| --- | --- |
| **文档版本** | v1.2（最终锁定基线） |
| **工具定位** | 面向 SoC 顶层与子系统集成的独立 Pinmux 编译器（Python + Excel / YAML + Jinja2） |
| **核心流水线** | 单一数据源（SSOT） → 统一中间模型（IR） → 静态规则门禁（Spec Linter） → 多端同步发射 |
| **覆盖下游** | RTL、SystemRDL 2.0 寄存器流、Innovus / ICC2、综合与 STA（Portable SDC）、低功耗（UPF）、形式与仿真验证、封装与 PCB |

---

## 1. 系统定位与核心架构原则

### 1.1 四大架构底线

1. **规划、工艺与总线接口三权分立**：
* **Excel 主表（`pinmux_spec.xlsx`）**：只描述芯片引脚规划、功能复用、电源域、测试覆写与封装归属；复用或直通由解析器根据填写内容自动推导，消除冗余列。
* **工艺描述（`pad_tech_{asic,fpga}.yaml`）**：完全封装 Foundry IO 库的端口命名、有效极性、编码真值表、Bank 联动线网（如 `POC`）、`CKMUX` 单元、物理朝向与 IBIS 型号；通过 `--tech` 切换 YAML 即可零改表支持 ASIC 流片与 FPGA 原型。
* **寄存器与权限外置（SystemRDL 2.0）**：`pinmux_gen` 不实现总线译码器、寄存器 `LOCK` 或写掩码，仅按 `CSR_Group` 导出带原生 `enum` 与静态字段裁剪的 SystemRDL 2.0 文件，交由已有寄存器脚本和外部总线防火墙（如 TZPC / XPU）统一处理访问控制。


2. **局部片段 + Manifest 契约（严禁越权）**：只输出 Pinmux 边界内的 SDC / UPF / PnR 局部片段，以及机器可读的 `pinmux_manifest.yaml` 契约文件供顶层 CRG、SDC、UPF 及集成脚本消费，不接管全芯片总控流程。
3. **同电源域物理收敛**：`pinmux_core_{domain}` 与 `dft_pad_bypass_{domain}` 按 `Power_Domain` 成对拆分，避免主域高速信号跨电源域长距离绕回常开域（AON）。
4. **确定性与可审计性**：所有生成产物按固定规则排序，文件头强制注入工具版本、输入文件 SHA256 摘要及禁止手工修改声明；每次生成同步导出纯文本 `pinmux_spec.snapshot.yaml` 供 Git diff 与 CI 审计。

### 1.2 架构借鉴与取舍（参考 OpenTitan）

| 维度 | 采纳项 | 明确舍弃项 | 本工具最终落地方式 |
| --- | --- | --- | --- |
| **工艺解耦** | 工艺无关 `pad_attr_t` 结构体与多目标（ASIC / FPGA）切换 | — | `pinmux_core` 与 `dft_pad_bypass` 零工艺依赖，工艺适配全部下沉至 `padring` |
| **复用拓扑** | 复用通道与专用直连通道分离管理 | 全交叉矩阵（Full Crossbar）；手动填写 `MIO`/`DIO` 分类列 | Per-Pad 固定 `Func0~N`；仅填 `Func0` 自动退化为零延迟直通并裁掉 `FUNC_SEL` |
| **开漏与属性合法性** | 硬件开漏 `od_en` 与虚拟开漏 `virt_od_en` 分离；按 Cell 裁剪合法属性 | 运行时硬件 WARL 掩码逻辑 | 在 SystemRDL 导出阶段对照 `pad_tech.yaml` 执行**静态 WARL 裁剪** |
| **低功耗与安全** | 休眠保持置于 Mux 之后、Pad 之前 | 巨石型 `topgen`、全链路 `mubi` 加固、内置 `LOCK`/Lifecycle | 休眠保持收口于电源域出口；权限控制通过 `CSR_Group` 移交外部总线接口 |
| **测试接管** | 声明式 `Dft_Role` 测试角色 | 依赖综合后网表硬插作为唯一路径 | 内建独立 DFT 硬旁路层，并支持 `rtl_mux` / `port_hook` 双流派切换 |

---

## 2. 硬件分层架构与信号处理规范

### 2.1 四层解耦 RTL 架构

1. **`pinmux_pkg.sv`（公共类型包）**：
* 定义工艺无关的 `pad_attr_t`（包含 `pull`、`ds`、`smt`、`sr`、`od_en`、`virt_od_en`、`ana_en`、`ie`、`oe`）及公共枚举类型。


2. **`pinmux_core_{domain}.sv`（按电源域拆分的纯数字复用核）**：
* 零工艺依赖，按 `Power_Domain` 独立实例化（如 `pinmux_core_aon`、`pinmux_core_main`）。
* 负责 `Func0~N` 自动直通/功能 Mux、全部功能输入的资格门控、多源输入 `IN_MUX`、多路时钟 `CKMUX` 及软件 `IE`/`OE` 覆写。


3. **`dft_pad_bypass_{domain}.sv`（同域配对的 DFT 硬旁路薄层）**：
* 与对应的 `pinmux_core_{domain}` 处于**同一电源域**，紧邻 `padring` 就近摆放。
* 独立于 `Func0~N` 与 APB 寄存器，由顶层硬连线测试信号直接驱动，负责多测试模式优先级裁决、未用脚三态兜底、`SCAN_CLK` 纯直通、模拟 `ANA_EN` 门控与防贯通漏电硬互锁。


4. **`padring_{target}.sv`（工艺适配与物理 IO 例化层）**：
* 纯结构化容器，不含业务组合逻辑，完全由 `pad_tech_{target}.yaml` 驱动。
* 负责极性取反（如 `oe` → `OEN`）、`PE/PS` 或 `PU/PD` 查表、`virt_od_en` 展开、Bank 级 `POC` 私有线网互联、模拟 `AIO` 纯 `inout wire` 穿出以及物理 IO Cell（或 FPGA `IOBUF`）例化。支持按 `split_by_side` 拆分为 `N`/`S`/`E`/`W` 四边子 Wrapper。



### 2.2 信号控制与覆写优先级链

数字与数模复用引脚的控制信号自内向外严格按以下 **6 级优先级**逐级覆盖（后级无条件覆盖前级）：

1. **正常功能层（`pinmux_core_{domain}`）**：按自动推导规则执行零延迟直通或 `FUNC_SEL` 选通；`Dir=O` 默认 `oe=1, ie=0`，`Dir=I` 默认 `oe=0, ie=1`，**`Dir=IO`（尤其是 `Is_OD=Y`）默认常开 `ie=1`**（支持 I2C 多主仲裁、Clock Stretching 与 GPIO 输出回读）。
2. **软件覆写层（`pinmux_core_{domain}`）**：当 `IE_OVR_EN=1` 或 `OE_OVR_EN=1` 时，由 `IE_OVR_VAL` / `OE_OVR_VAL` 强行覆盖方向控制。
3. **休眠保持与域边界钳位（`dft_pad_bypass_{domain}` 出口）**：
* 软件休眠模式在 DFT 旁路中生效。含开漏功能的引脚选 TIE1 时释放总线。保持优先采用 IO Cell 的 RTE，目标不具备相应硬件时使用常开锁存器。
* 生成器按可达 KEEP、FUNC_HOLD、原型 RTE 模拟和域出口保存需求生成 `pinmux_ret_aon.sv`。按 [集成说明](INTEGRATION.md) 将最终控制接到常开模块，在 ISO 前独立拉高 save。


4. **DFT 硬旁路层（`dft_pad_bypass_{domain}`）**：测试模式下全片被测域均上电，按 `03_DftModes.Priority` 降序裁决；命中 `04_DftPinMap` 的借用脚切入测试通路，未命中的非纯模拟脚按 `Unused_Pad_Policy` 兜底。
5. **模拟防贯通硬件互锁（`dft_pad_bypass_{domain}` 出口）**：只要最终生效的 `ana_en_eff == 1`（正常模式开启或 `ATB` 模式 `ANA_FORCE` 强开），硬件强制锁定 `IE=0, OE=0, PULL=NONE, KEEPER=0`，杜绝模拟中间电平引发数字输入缓冲器贯通电流。
6. **工艺编码与极性适配（`padring_{target}`）**：执行 `active: low` 取反、上下拉/驱动编码映射，以及 `virt_od_en` 展开（`Dir=O` 为 `cell_i=0, cell_oe=~pad_o`；`Dir=IO` 为 `cell_i=0, cell_oe=pad_oe & ~pad_o`）。

### 2.3 自动直通推导与输入资格门控

* **`Func0~N` 自动推导规则**：
* **仅 `Func0` 非空**：自动退化为直通（`has_mux=false`），零组合逻辑延迟，SystemRDL 自动裁掉 `FUNC_SEL`。
* **2 个及以上有效功能，或仅 1 个功能但位于非 `Func0`**：生成标准 `FUNC_SEL` 复用（`has_mux=true`）。若需为单功能脚预留 Metal ECO 扩展槽位，在 `Func1` 填 `RSVD` 即可。
* **`Func0~N` 全空**（如纯 `POR_N`、纯 `MODE_ENTRY` 脚）：不连入 `pinmux_core` 业务通路；若无电气可配属性则不分配寄存器。


* **全量输入资格门控（防复用串扰）**：无论单源还是多源 `IN_MUX`，所有功能输入信号均强制插入资格校验，未选中时钳位至 `02_SignalAttr.Idle_Val`：
```systemverilog
// 单源/多源输入统一资格门控示例
assign pad_a_uart0_rx_en   = (cfg_pad_a_func_sel == FUNC_UART0_RX) & ~pad_a_ana_en_eff & ~dft_func_in_iso;
assign uart0_rx_from_pad_a = pad_a_uart0_rx_en ? pad_a_c : 1'b1; // Idle_Val = 1

```


自动直通脚省略 `func_sel` 比较项，仅保留 `~ana_en_eff & ~dft_func_in_iso`。多 Pad 共享同一 IP 输入时，默认由 `IN_MUX_{SIGNAL}` 寄存器（`REG_SEL`）二级选通，非法选通值或全部未选中时输出 `Idle_Val`。

### 2.4 时钟支路、IP 侧命名与 DFT 双模式

* **按方向区分的时钟处理**：
* **多路时钟输出复用**（同一 Pad 复用多个输出时钟）：在 `pinmux_core` 的 `O` 路径例化 `pad_tech.yaml` 中的 `CKMUX` 平衡二叉树。
* **多 Pad 共享时钟输入**：在 `IN_MUX` 的 `C` 路径例化 `CKMUX`。
* **`SCAN_CLK` / `SCAN_RST` 测试输入旁路**：在 `dft_pad_bypass` 侧保证 `pad_c → dft_scan_clk` 为**零组合逻辑纯直通**（直接扇出至顶层 CRG 内部的时钟切换器），不插多余 `CKMUX`。


* **IP 侧默认展开端口命名**：
* 统一采用 `pin_{signal_lower}_{dir}`（`Dir=O` → `input logic pin_uart0_tx_o`；`Dir=I` → `output logic pin_uart0_rx_i`；`Dir=IO` → `_o` / `_i` / `_oe` 三端口）。
* 总线信号默认逐位展开（如 `GPIO0[0]` → `pin_gpio0_0_o` / `_i` / `_oe`），天然兼容跨 `AON` / `MAIN` 域拆分；声明按 `Owner_IP` 分组并在行尾附物理引脚溯源注释。个别超宽规整总线可在 `02_SignalAttr.Port_Style` 显式设为 `pack`。


* **DFT 硬旁路双流派开关（`00_Global.dft_bypass_gen`）**：
* `rtl_mux`（默认）：生成完整硬旁路逻辑。
* `port_hook` 保留模拟互锁、休眠控制和模式入口保护，标记边界 `dont_touch`。测试接管由综合网表阶段实现。



### 2.5 三种模拟直通形态与物理铁律

| `Pad_Kind` | 适用场景 | `padring` 行为 | 数字核与 DFT 行为 | 寄存器 |
| --- | --- | --- | --- | --- |
| **`ANA_MIXED`** | GPIO 复用 ADC / DAC / COMP | 例化 `mixed_ana` Cell，`AIO` 以 `inout wire` 直接穿出 `padring`（支持带开关 `sw_en_port` 或常连抽头 `null`） | 走完整数字路径，出口硬互锁防贯通；`SCAN`/`IDDQ` 默认强关 `ana_en=0`，`ATB` 模式按 `ANA_FORCE` 强开 | 有（含 `ANA_EN`） |
| **`ANA_CELL`** | 独立 ADC、VREF、BG、ATB | 仅例化纯模拟 ESD Cell，`PAD` ↔ `AIO` 纯 `inout wire` 直通 | **完全旁路**，彻底豁免数字 `Unused_Pad_Policy` | 无 |
| **`ANA_DIRECT`** | XTAL、USB、MIPI、PCIe、LPDDR 等自带 IO 硬核 | **不例化任何 Foundry Cell**（`module: null`），记录在 Manifest 供 `chip_top` 同网直连 | **完全旁路**，彻底豁免数字 `Unused_Pad_Policy` | 无 |

* **网表安全铁律**：所有 `PAD` 端口及 `Analog_Sig` 必须声明为 `inout wire`，严禁声明 `logic` 或生成单向 `assign`（确保 AMS 混合仿真电流连续性与 LVS 网表连通性）。
* **FPGA 平滑降级**：切换 `pad_tech_fpga.yaml` 后，`ANA_DIRECT` / `ANA_CELL` 按 `fpga_analog_mode`（`stub` 或 `omit`）自动处理，`ANA_MIXED` 保留纯数字 `IOBUF` 且 `AIO` 悬空。

---

## 3. 工程目录结构与 CLI

### 3.1 项目目录结构

```text
pinmux_gen/
├── config/
│   ├── pad_tech_asic.yaml         # ASIC 工艺库字典（含 Bank POC 线网、朝向、IBIS）
│   ├── pad_tech_fpga.yaml         # FPGA 原型映射字典
│   └── reg_layout.yaml            # SystemRDL 2.0 位域模板与外部 CSR 工具调用契约
├── input/
│   ├── pinmux_spec.xlsx           # 用户维护的主配置表（7 张 Sheet）
│   └── pinmux_spec.snapshot.yaml  # 自动导出的纯文本快照（Git diff 审计用）
├── src/
│   ├── cli.py                     # CLI 入口（init-excel / lint / gen / diff-pkg）
│   ├── ir.py                      # 统一中间数据模型（Pad / Signal / Bank / DftMode / Timing）
│   ├── parser.py                  # Excel + YAML 解析、总线通配符展开、自动直通推导
│   ├── linter.py                  # 静态规则检查引擎（Error 阻断 / Warning 汇总）
│   ├── csr_adapter.py             # SystemRDL 2.0 导出（静态 WARL 裁剪 + 原生 enum）与调用
│   ├── pkg_diff.py                # 封装厂回传 Ballmap 双向回读核对
│   ├── template_gen.py            # 生成带数据验证下拉框的标准 Excel 模板
│   └── emitters/                  # rtl / pnr / sdc / upf / verify / pkg_pcb / manifest
├── templates/                     # Jinja2 模板集合
└── out/
    ├── rtl/                       # pinmux_pkg.sv, pinmux_core_{domain}.sv, dft_pad_bypass_{domain}.sv, [pinmux_ret_aon.sv], padring_{target}.sv
    ├── csr/                       # pinmux_csr_{csr_group}.rdl
    ├── pnr/                       # chip.io / innovus_bump.tcl, icc2_io_place.tcl, pinmux_preserve_{snps,cdns}.tcl
    ├── sdc/                       # pinmux_case_func_base.sdc, pinmux_case_func_{scenario}.sdc, pinmux_case_{dft}.sdc, pinmux_exceptions.sdc
    ├── upf/                       # pinmux_upf_fragment.upf
    ├── verify/                    # formal_conn_func.csv, formal_conn_{dft}.csv, tb_pinmux_smoke.sv
    ├── pkg_pcb/                   # pkg_pinmap.csv, pcb_symbol_pins.csv, ibis_map.csv, hw_pinout_guide.xlsx
    └── manifest/                  # pinmux_manifest.yaml

```

### 3.2 命令行接口

```bash
# 生成带下拉校验和表头样式的标准 7-Sheet Excel 模板
pinmux_gen init-excel --tech config/pad_tech_asic.yaml --out input/pinmux_spec.xlsx

# 仅跑 Spec Linter（CI 门禁，--strict 将 Warning 升级为阻断）
pinmux_gen lint --spec input/pinmux_spec.xlsx --tech config/pad_tech_asic.yaml --strict

# 全量生成 ASIC 产物并自动调用已有 SystemRDL 寄存器脚本
pinmux_gen gen --spec input/pinmux_spec.xlsx \
               --tech config/pad_tech_asic.yaml \
               --reg-layout config/reg_layout.yaml \
               --out out/ --run-csr

# 零改表切换 FPGA 原型目标
pinmux_gen gen --spec input/pinmux_spec.xlsx \
               --tech config/pad_tech_fpga.yaml \
               --out out_fpga/ --targets rtl,manifest

# 封装厂回传球号/顺序表双向回读防呆校验
pinmux_gen diff-pkg --spec input/pinmux_spec.xlsx --returned returned_ballmap.csv

```

---

## 4. 配置文件规范（YAML）

### 4.1 工艺描述文件：`pad_tech_asic.yaml`

```yaml
meta:
  target: "asic"                  # asic | fpga
  foundry: "TSMC"
  process: "28HPC+"
  version: "1.2"
  fpga_analog_mode: "stub"        # 仅 fpga 有效: stub | omit

# 四边物理朝向映射（吸收 Foundry 库 R0 基准方向差异）
side_orient:
  N: "R180"
  S: "R0"
  E: "R90"
  W: "R270"

# 时钟安全标准单元（供多时钟输出/输入复用使用）
std_cells:
  ckmux2:
    module: "CKMUX2D2BWP30P140"
    ports: { i0: "I0", i1: "I1", sel: "S", z: "Z" }
    dont_touch_synth: true
    size_only_pnr: true

electrical_enums:
  pull: ["NONE", "PU", "PD", "KEEPER"]
  slew: ["SLOW", "FAST"]

# 物理环辅助单元（PG / Corner / Rail Breaker / POC / Filler）
phys_cells:
  VDDIO_1V8: { module: "PVDD2DGZ_H",  kind: "PG",      supply_pins: ["VDDPST"], supply_roles: { VDDPST: io_vdd } }
  VSSIO_1V8: { module: "PVSS2DGZ_H",  kind: "PG",      supply_pins: ["VSSPST"], supply_roles: { VSSPST: io_vss } }
  VDDCORE:   { module: "PVDD1DGZ_H",  kind: "PG",      supply_pins: ["VDD"], supply_roles: { VDD: core_vdd } }
  VSSCORE:   { module: "PVSS1DGZ_H",  kind: "PG",      supply_pins: ["VSS"], supply_roles: { VSS: core_vss } }
  POC_1V8:
    module: "PPOC_1V8_H"
    kind: "POC"
    supply_pins: ["VDD", "VDDPST"]
    supply_roles: { VDD: core_vdd, VDDPST: io_vdd }
    bank_net_drivers: { POC_OUT: "poc_h" }   # 驱动所属 IO_Bank 的私有 poc_h 线网
  CORNER:  { module: "PCORNERG_H",  kind: "CORNER" }
  BREAKER: { module: "PFILLER_BRK", kind: "BREAKER" }
  FILLERS: ["PFILLER20_H", "PFILLER10_H", "PFILLER5_H", "PFILLER1_H"]

# 信号与模拟 IO Cell 映射字典
io_cells:
  GPIO_1V8_BI:
    module: "PRDW1216SCDG_H"
    category: "digital_bi"        # digital_bi | digital_in | mixed_ana | ana_cell | ana_direct
    voltages: ["1.8V"]
    fail_safe: false
    native_od: false              # false 时 padring 自动展开 virt_od_en
    ibis_model: "PRDW1216_1V8"
    supply_pins: { core_vdd: "VDD", core_vss: "VSS", io_vdd: "VDDPST", io_vss: "VSSPST" }
    bank_net_sinks: { POC: "poc_h" }         # 自动连至同 Bank 的 POC 驱动网
    ports:
      pad:        { name: "PAD" }
      i:          { name: "I",   active: "high" }
      c:          { name: "C",   active: "high" }
      oe:         { name: "OEN", active: "low"  }
      ie:         { name: "IE",  active: "high" }
      smt:        { name: "SMT", active: "high" }
      sr:         { name: "SR",  active: "high" }
      ds:         { name: "DS",  width: 2 }
      pull_ports: ["PE", "PS"]
      hold:       { name: "RTE", active: "high" }
    encode:
      pull: { NONE: "2'b00", PD: "2'b10", PU: "2'b11" }
      ds:   { 2mA: "2'b00", 4mA: "2'b01", 8mA: "2'b10", 12mA: "2'b11" }
      slew: { FAST: "1'b0", SLOW: "1'b1" }
    tie_offs: {}

  I2C_1V8_FS:
    module: "PRDW_I2C_FS_1V8"
    category: "digital_bi"
    voltages: ["1.8V", "3.3V_TOL"]
    fail_safe: true
    native_od: true
    ibis_model: "PRDW_I2C_FS"
    supply_pins: { core_vdd: "VDD", core_vss: "VSS", io_vdd: "VDDPST", io_vss: "VSSPST" }
    bank_net_sinks: { POC: "poc_h" }
    ports:
      pad: { name: "PAD" }
      i:   { name: "I",  active: "high" }
      c:   { name: "C",  active: "high" }
      oe:  { name: "OE", active: "high" }
      ie:  { name: "IE", active: "high" }
      od:  { name: "OD", active: "high" }
      pull_ports: ["PU", "PD"]
    encode:
      pull: { NONE: "2'b00", PU: "2'b10", PD: "2'b01" }
      ds:   { 4mA: "1'b0", 8mA: "1'b1" }

  GPIO_ANA_SW_1V8:
    module: "PANA_SW_1V8"
    category: "mixed_ana"
    voltages: ["1.8V"]
    native_od: false
    ibis_model: "PANA_SW_1V8"
    supply_pins: { core_vdd: "VDD", core_vss: "VSS", io_vdd: "AVDD18", io_vss: "AVSS" }
    bank_net_sinks: { POC: "poc_h" }
    analog:
      aio_port: "AIO"
      sw_en_port: { name: "ANA_EN", active: "high" }  # 常连抽头无开关脚时设 null
      force_dig_off: ["ie", "oe", "pull", "keeper"]
    ports:
      pad: { name: "PAD" }
      i:   { name: "I",   active: "high" }
      c:   { name: "C",   active: "high" }
      oe:  { name: "OEN", active: "low"  }
      ie:  { name: "IE",  active: "high" }
      pull_ports: ["PE", "PS"]
    encode:
      pull: { NONE: "2'b00", PD: "2'b10", PU: "2'b11" }
      ds:   { 4mA: "1'b0", 8mA: "1'b1" }

  PAD_ANA_ONLY_1V8:
    module: "PANALOG_ESD_1V8"
    category: "ana_cell"
    voltages: ["1.8V", "3.3V"]
    supply_pins: { io_vdd: "AVDD18", io_vss: "AVSS" }
    analog: { aio_port: "AIO" }
    ports: { pad: { name: "PAD" } }

  HARD_MACRO_BYPASS:
    module: null                  # 不例化物理 Cell，由 Manifest 输出至 chip_top 纯线直连
    category: "ana_direct"
    voltages: ["ANY"]

```

### 4.2 寄存器布局与 SystemRDL 契约：`reg_layout.yaml`

```yaml
reg_width: 32
addr_step: 0x4

# 1 Pad = 1 寄存器标准模板（不含 LOCK 与写掩码，访问控制归外部接口/防火墙）
# warl_require 不满足时，csr_adapter 在 RDL 中自动执行静态裁剪（省略或生成 RO=0）
pad_reg_fields:
  - { name: "FUNC_SEL",   bits: "3:0",   sw: "rw", hw: "r", warl_require: "has_mux",          rst_from: "Rst_Func",      bind_enum: true }
  - { name: "PULL",       bits: "5:4",   sw: "rw", hw: "r", warl_require: "ports.pull_ports", rst_from: "Rst_Pull" }
  - { name: "DS",         bits: "8:6",   sw: "rw", hw: "r", warl_require: "ports.ds",         rst_from: "Rst_DS" }
  - { name: "SMT",        bits: "9:9",   sw: "rw", hw: "r", warl_require: "ports.smt",        rst_from: "Rst_SMT" }
  - { name: "SR",         bits: "10:10", sw: "rw", hw: "r", warl_require: "ports.sr",         rst_from: "Rst_SR" }
  - { name: "IE_OVR_EN",  bits: "11:11", sw: "rw", hw: "r", warl_require: "ports.ie",         rst_from: "Rst_IE_OvrEn" }
  - { name: "IE_OVR_VAL", bits: "12:12", sw: "rw", hw: "r", warl_require: "ports.ie",         rst_from: "Rst_IE_OvrVal" }
  - { name: "OE_OVR_EN",  bits: "13:13", sw: "rw", hw: "r", warl_require: "ports.oe",         rst_from: "Rst_OE_OvrEn" }
  - { name: "OE_OVR_VAL", bits: "14:14", sw: "rw", hw: "r", warl_require: "ports.oe",         rst_from: "Rst_OE_OvrVal" }
  - { name: "ANA_EN",     bits: "15:15", sw: "rw", hw: "r", warl_require: "is_mixed_ana",     rst_from: "Rst_Ana_En" }
  - { name: "SLEEP_MODE", bits: "18:16", sw: "rw", hw: "r", warl_require: "has_sleep",        rst_from: "Sleep_Mode" }

in_mux_reg:
  base_align: 0x100
  name_template: "IN_MUX_{signal_upper}"
  field_name: "SEL"

external_csr_tool:
  export_format: "systemrdl"
  omitted_field_policy: "omit"    # omit（留空 Reserved） | ro_zero（显式 sw=r; hw=na; reset=0）
  command: "python3 {tool_path} --in {rdl_file} --out {out_dir} --prefix pinmux_csr_{csr_group}"
  # 供 pinmux_core 与 Portable SDC 锚定模块边界端口（免疫综合 MBIT 寄存器合并）
  core_cfg_port_pattern: "cfg_{reg_lower}_{field_lower}"
  csr_hwif_expr: "hwif_out.{reg_lower}.{field_lower}.value"

```

---

## 5. 用户输入主表规范（`pinmux_spec.xlsx`）

主表包含 **7 张 Sheet**，单封装设计（无多 SKU 列矩阵）。

### 5.1 Sheet `00_Global`（全局参数）

| Key | 类型 / 枚举 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `chip_name` | string | `soc_top` | 芯片前缀与顶层模块名 |
| `max_func_num` | int | `8` | 单个 Pad 最大复用档位数 |
| `split_by_domain` | bool | `true` | 是否按 `Power_Domain` 拆分 `pinmux_core` 与 `dft_pad_bypass` |
| `split_by_side` | bool | `false` | `padring` 是否按 `N`/`S`/`E`/`W` 拆分子 Wrapper |
| `pkg_style` | `wire_bond_single` / `wire_bond_staggered` / `flip_chip` | `wire_bond_single` | 封装形态，驱动 Innovus / ICC2 对应布局脚本 |
| `pg_in_rtl` | bool | `false` | PG / Corner / Breaker / POC 是否在 `padring.sv` 中例化（`false` 时由物理设计流程创建并核对接线） |
| `dft_bypass_gen` | `rtl_mux` / `port_hook` | `rtl_mux` | 生成完整 DFT 旁路或保留安全逻辑供网表插入 |
| `default_oe_pol` | `high` / `low` | `high` | `02_SignalAttr` 未显式指定时的 IP 侧 `OE` 极性 |
| `reg_addr_step` | hex | `0x4` | 未手填 `Reg_Offset` 时的组内地址自增步长 |

### 5.2 Sheet `01_PinList`（物理引脚总表，按物理顺序排列）

| 列名 | 必填 | 示例 | 说明 |
| --- | --- | --- | --- |
| `Ring_Order` | 否 | `1`, `2`, `3` | 物理环顺序（留空按行号顺序） |
| `Pad_Name` | 是 | `PAD_UART0_TX` | 顶层物理端口名，全局唯一 |
| `Pad_Kind` | 否 | `DIGITAL` | 留空默认 `DIGITAL`；枚举：`DIGITAL` / `ANA_MIXED` / `ANA_CELL` / `ANA_DIRECT` / `PG` / `BREAKER` / `CORNER` / `POC` |
| `Ball_No` | 否 | `A12` / `NC` | 单封装球号；未邦定脚填 `NC`（自动触发防浮空检查） |
| `Side` | 是 | `N` | `N` / `S` / `E` / `W`（Corner 填 `NE`/`NW`/`SE`/`SW`） |
| `Ring_Row` | 否 | `OUTER` | 仅 `wire_bond_staggered` 使用：`OUTER`（默认）或 `INNER` |
| `Bump_Coord` | 否 | `1200.5,3400.0` | 仅 `flip_chip` 使用的 Bump 坐标（um） |
| `IO_Bank` | 是 | `BANK0_1V8` | 必须存在于 `05_IoBanks` |
| `Power_Domain` | 条件 | `AON` / `MAIN` | 控制逻辑所属电源域（纯模拟/物理环单元留空） |
| `CSR_Group` | 否 | `MAIN_SEC` | 寄存器拆分与权限隔离分组；留空默认等于 `Power_Domain` |
| `IO_Voltage` | 是 | `1.8V` | 与 `pad_tech.yaml` 和 `05_IoBanks` 交叉校验 |
| `Cell_Type` | 是 | `GPIO_1V8_BI` | 匹配 `pad_tech.yaml` 的 `io_cells` 或 `phys_cells` |
| `Reg_Offset` | 否 | `0x000` | 留空在同 `CSR_Group` 内按 `reg_addr_step` 自动分配 |
| `Rst_Func` | 条件 | `0` 或 `GPIO0[0]` | `has_mux=true` 时必填；单 `Func0` 自动直通脚须为 `0` 或留空 |
| `Rst_Pull` | 条件 | `PU` | `NONE` / `PU` / `PD` / `KEEPER` |
| `Rst_DS` | 条件 | `4mA` | 属于对应 `Cell_Type.encode.ds` |
| `Rst_SMT` | 否 | `0` | 复位施密特触发使能（默认 `0`） |
| `Rst_SR` | 否 | `SLOW` | 复位压摆率（默认 `SLOW`） |
| `Rst_IE` / `Rst_OE` | 否 | `AUTO` | `AUTO` 跟随当前功能方向；填 `0`/`1` 设复位 `*_OVR_EN=1, *_OVR_VAL=0/1` |
| `Sleep_Mode` | 否 | `HIGHZ` | `NONE` / `TIE0` / `TIE1` / `HIGHZ` / `KEEP` |
| `Hold_Ctrl` | 条件 | `main_pad_hold` | 非 `NONE` 休眠保持时必填 |
| `Analog_Sig` | 条件 | `adc0_ch3` | `ANA_MIXED` / `ANA_CELL` / `ANA_DIRECT` 必填 |
| `Rst_Ana_En` | 条件 | `0` | 仅 `ANA_MIXED` 有效（默认 `0`） |
| `Strap_Sig` | 否 | `boot_mode[0]` | 上电启动采样脚旁路信号名 |
| `Diff_Pair` | 否 | `USB0_D` | 差分对组名（用于封装约束及 `diff-pkg` 防拆散保护） |
| `Signal_Class` | 否 | `HighSpeed` | `PG` / `Analog` / `Clock` / `HighSpeed` / `GPIO` / `Reset` |
| `Func0` .. `FuncN` | 条件 | `GPIO0[0]` | 自动推导直通或复用；空置填 `-` 或留空 |

### 5.3 Sheet `02_SignalAttr`（内部 IP 信号属性表）

支持总线通配符（如 `GPIO0[*]`、`SPI0_D[3:0]`）：

| 列名 | 必填 | 示例 | 说明 |
| --- | --- | --- | --- |
| `Signal_Name` | 是 | `UART0_RX` / `GPIO0[*]` | 与 `01_PinList` 中 `Func*` 匹配 |
| `Owner_IP` | 否 | `uart0` | 归属 IP/子系统（用于 RTL 端口分组注释与 Manifest 索引） |
| `Dir` | 是 | `I` / `O` / `IO` | 相对内部 IP 方向 |
| `Idle_Val` | 条件 | `1` | **`Dir` 为 `I` 或 `IO` 时必填**：未选中或隔离时的钳位电平 |
| `OE_Pol` | 否 | `high` / `low` | `IO` 信号 `oe` 极性，留空走 `default_oe_pol` |
| `Is_Clock` | 否 | `Y` / `N` | `Y` 且发生多路时钟复用时自动例化 `CKMUX` |
| `Is_OD` | 否 | `Y` / `N` | 开漏信号，自动映射 `od_en` 或 `virt_od_en` 且默认 `IE=1` |
| `Multi_Src_Mode` | 否 | `REG_SEL` | 多 Pad 复用到同一 IP 输入的仲裁：`REG_SEL`（默认）或 `PRI_ORDER` |
| `Port_Style` | 否 | `expand` | IP 侧端口风格：`expand`（默认，逐位展开 `pin_gpio0_0_o`）或 `pack`（打包向量） |

### 5.4 Sheet `03_DftModes`（测试模式优先级与未用脚策略）

| 列名 | 必填 | 示例 | 说明 |
| --- | --- | --- | --- |
| `Mode_Name` | 是 | `IDDQ` / `SCAN` / `MBIST` / `ATB` | 测试模式唯一标识 |
| `Priority` | 是 | `100` | 数值越大优先级越高（严格唯一） |
| `Enable_Expr` | 是 | `dft_scan_mode` | 顶层硬连线使能端口或简单布尔表达式 |
| `Unused_Pad_Policy` | 是 | `OE0_IE0_KEEP_PULL` | `OE0_IE0_PULL_NONE`（IDDQ）、`OE0_IE0_KEEP_PULL`（SCAN）、`FUNC_HOLD`、`FUNC_KEEP` |
| `Force_Ana_Off` | 否 | `Y` | `Y` 时未标注 `ANA_FORCE` 的 `ANA_MIXED` 引脚强制 `ana_en=0` |

### 5.5 Sheet `04_DftPinMap`（测试引脚借用明细）

| 列名 | 必填 | 示例 | 说明 |
| --- | --- | --- | --- |
| `Mode_Name` | 是 | `SCAN` | 必须存在于 `03_DftModes` |
| `Pad_Name` | 是 | `PAD_GPIO0_0` | 被借用物理 Pad |
| `Dft_Role` | 是 | `SCAN_CLK` | `SCAN_CLK` / `SCAN_RST` / `SCAN_IN` / `SCAN_OUT` / `SCAN_BI` / `MODE_ENTRY` / `ANA_FORCE` |
| `Dft_Sig` | 条件 | `dft_scan_clk` | `dft_pad_bypass_{domain}` 暴露的测试端口名（`ANA_FORCE` 留空） |
| `Attr_Override` | 否 | `DS=8mA;PULL=NONE` | 可选覆写键值；留空按 `Dft_Role` 自动推导安全属性 |

**`Dft_Role` 默认推导规则**：

* `SCAN_CLK` / `SCAN_RST`：`IE=1, OE=0, OD=0, ANA=0, SMT=1`，输入路径纯直通零组合门。
* `SCAN_IN`：`IE=1, OE=0, OD=0, ANA=0`，输入旁路至 `Dft_Sig` 并隔离功能 IP 至 `Idle_Val`。
* `SCAN_OUT`：`IE=0, OE=1, OD=0, ANA=0`，强制推挽输出。
* `SCAN_BI`：`IE=1, OE=Dft_Sig_oe, OD=0, ANA=0`。
* `MODE_ENTRY`：`IE=1, OE=0, OD=0, ANA=0`，全模式豁免 `IE=0` 门控防止自锁死。
* `ANA_FORCE`：`IE=0, OE=0, OD=0, ANA=1`，触发模拟防贯通互锁。

### 5.6 Sheet `05_IoBanks`（IO Bank 与供电轨）

| 列名 | 必填 | 示例 | 说明 |
| --- | --- | --- | --- |
| `IO_Bank` | 是 | `BANK0_1V8` | Bank 唯一名称 |
| `IO_Supply_Net` | 是 | `VDDIO_1V8` | UPF IO 侧电源网 |
| `IO_Ground_Net` | 是 | `VSSIO` | UPF IO 侧地网 |
| `Core_Supply_Net` | 是 | `VDD_MAIN` | Core 侧电源网 |
| `Core_Ground_Net` | 是 | `VSS` | Core 侧地网 |
| `Nominal_Voltage` | 是 | `1.8V` | 与 `01_PinList.IO_Voltage` 校验 |
| `Max_SSO_Ratio` | 否 | `8` | 每对 VDDIO/VSSIO 允许承载的最大输出/高速脚数 |

### 5.7 Sheet `06_TimingModes`（高速功能 STA 场景）

| 列名 | 必填 | 示例 | 说明 |
| --- | --- | --- | --- |
| `Scenario_Name` | 是 | `func_qspi_boot` | 生成对应 `pinmux_case_func_qspi_boot.sdc` |
| `Pad_Name` | 是 | `PAD_QSPI_CLK` | 需锁定档位的关键引脚 |
| `Lock_Func` | 是 | `QSPI0_CLK` 或 `1` | 锁定功能名或档位索引 |
| `Lock_InMux_Pad` | 否 | `PAD_UART0_RX` | 多源 `IN_MUX` 场景下锁定的来源 Pad |

---

## 6. SystemRDL 2.0 寄存器对接规范（`csr_adapter.py`）

1. **按 `CSR_Group` 拆表与权限解耦**：
* 同一 `CSR_Group` 生成一份独立 `out/csr/pinmux_csr_{csr_group}.rdl`。不同安全等级或电源域的引脚通过 `CSR_Group` 天然隔离为独立 APB Slave，外部防火墙按 Slave 粒度管控访问权限。


2. **静态 WARL 裁剪与原生 `enum` 绑定**：
* 仅对 `has_mux=true` 的 Pad 生成 `FUNC_SEL` 字段，并自动生成局部 `enum` 绑定至 `encode`，下游软件头文件自动获得外设级宏定义：
```rdl
enum pad_uart0_tx_func_e {
    GPIO0_0  = 0 { desc = "GPIO0[0]"; };
    UART0_TX = 1 { desc = "UART0_TX"; };
};
reg pad_uart0_tx_t {
    field { sw = rw; hw = r; encode = pad_uart0_tx_func_e; } func_sel[3:0] = 0;
    field { sw = rw; hw = r; } pull[5:4] = 2'b11;
    field { sw = rw; hw = r; } ds[8:6]   = 3'b001;
};

```


* 对于 `has_mux=false`（自动直通）或 `pad_tech.yaml` 中未配置的电气位域（如输入 Pad 无 `ds`/`oe`），按 `omitted_field_policy` 自动省略或降级为 `RO=0`。


3. **自动追加 `IN_MUX` 寄存器**：在同组 Pad 寄存器末尾按 `base_align` 对齐生成多源输入选通寄存器，并同步绑定来源 Pad `enum`。
4. **RTL 与 SDC 边界绑定**：`pinmux_core_{domain}` 通过显式扁平/结构体边界端口接收 CSR 输出，彻底隔绝内部综合优化对路径命名的影响。

---

## 7. 静态规则门禁引擎（Spec Linter）

所有 `ERROR` 级违规立即阻断生成；`WARNING` 汇总输出（`--strict` 升级为阻断）。

| 类别 | 级别 | 规则说明 |
| --- | --- | --- |
| **基础唯一性** | ERROR | `Pad_Name`、`Ball_No`（除 `NC`）、同 `CSR_Group` 内 `Reg_Offset`、`03_DftModes.Priority` 均不可重复 |
| **工艺与电压匹配** | ERROR | `Cell_Type`、`IO_Voltage`、`Rst_Pull`/`DS`/`SR` 合法存在于 `pad_tech.yaml` 且与 `05_IoBanks.Nominal_Voltage` 一致 |
| **自动直通与信号** | ERROR | `Func*` 全匹配 `02_SignalAttr`；所有 `I`/`IO` 信号必填 `Idle_Val`；单 `Func0` 自动直通脚的 `Rst_Func` 必须为 `0` 或留空 |
| **Bank POC 闭环** | ERROR | 某 `IO_Bank` 内任意 IO Cell 声明了 `bank_net_sinks`（如 `poc_h`），该 Bank 必须包含对应 `bank_net_drivers` 的 `POC` Cell |
| **模拟直通合规** | ERROR | `ANA_*` 必填唯一 `Analog_Sig`；`DIGITAL` 禁填 `Analog_Sig`；`ANA_CELL`/`ANA_DIRECT` 禁填 `Func*` 与数字 `Dft_Role`；`ANA_MIXED` 必须匹配 `mixed_ana` Cell |
| **DFT 防自锁死** | ERROR | 出现在 `03_DftModes.Enable_Expr` 中的输入 Pad 必须标为 `MODE_ENTRY`（或纯输入直通脚），全模式禁止门控 `IE=0` |
| **Strap 复位安全** | ERROR | 填写 `Strap_Sig` 的 Pad 在复位瞬间必须满足 `Rst_IE=1`、`Rst_OE=0`、`Rst_Ana_En=0` 且 `Rst_Func` 非纯输出 |
| **未邦定脚防浮空** | ERROR | `Ball_No=NC` 的数字引脚必须满足复位态 `Rst_IE=0` 或 `Rst_Pull != NONE`，杜绝量产浮空漏电 |
| **电源域一致性** | ERROR | 同一 `CSR_Group` 内所有 Pad 必须属于同一个 `Power_Domain`，禁止单个 CSR 模块跨电源域 |
| **时钟单元就绪** | ERROR | 存在多路 `Is_Clock=Y` 复用时，`pad_tech.yaml` 必须定义 `std_cells.ckmux2` |
| **封装回读保护** | ERROR | `diff-pkg` 模式下，禁止封装厂回传表误改 `Analog_Sig`、拆散 `Diff_Pair` 或跨 `IO_Bank` 调换引脚 |
| **多源与物理健康度** | WARNING | 1-to-N 输出同设为 `Rst_Func` 提示核对；跨 `Power_Domain` 共享输入提示加 ISO；Bank SSO 超标或相邻不同 Bank 缺 `BREAKER` 告警 |

---

## 8. 下游多端交付与签核交接规范

### 8.1 后端物理实现（`out/pnr/`）

* **三形态封装布局脚本**：
* `wire_bond_single`：Innovus `version: 2` `chip.io` + ICC2 单环 `create_io_ring` / `create_io_guide` / `place_io`。
* `wire_bond_staggered`：结合 `Ring_Row`（`OUTER` / `INNER`）生成交错偏移与双环 IO 约束。
* `flip_chip`：结合 `Bump_Coord` 生成 Innovus / ICC2 的 Bump 创建与 RDL 绑定 Tcl。
* 若 `pg_in_rtl=false`，在放置命令前自动注入 `create_cell` 创建 PG / Corner / Breaker / POC。


* **分阶段保护约束（`pinmux_preserve_snps.tcl` / `pinmux_preserve_cdns.tcl`）**：

| 目标对象 | 综合阶段（DC / Genus） | PnR 阶段（ICC2 / Innovus） | 作用 |
| --- | --- | --- | --- |
| 物理 IO Cell 实例 | `set_dont_touch` | `set_dont_touch` | 防止优化替换或删减 IO Cell |
| 顶层 `PAD` 网与模拟线网（`AIO`/`ANA_DIRECT`） | `set_dont_touch [get_nets ...]` | `set_dont_touch [get_nets ...]` | 严禁在模拟直通线上插数字 Buffer |
| 时钟 `CKMUX` 实例 | `set_dont_touch` | **`set_size_only`** | 综合防拆毛刺，PnR 允许 CTS 调整驱动 |
| `pinmux_core_{domain}` / CSR 边界 | 禁止 `ungroup` | 保持端口边界 | 保障 Portable SDC 端口锚点有效 |
| `dft_pad_bypass_{domain}`（仅 `port_hook`） | `set_dont_touch` | 移交 DFT 后解除 | 保留网表替换边界 |

### 8.2 可移植 STA / SDC（`out/sdc/`）

所有片段通过变量 `${PINMUX_HIER_PREFIX}` 传入层级前缀，并**锚定在模块边界端口**（免疫综合 MBIT 合并改名）：

* `pinmux_case_func_base.sdc`：全量 `03_DftModes` 控制端设 `set_case_analysis 0`。
* `pinmux_case_{dft_mode}.sdc`：单测试模式设 `1`、其余测试模式设 `0`。
* `pinmux_case_func_{scenario}.sdc`：按 `06_TimingModes` 锁定关键引脚的 `FUNC_SEL` 与 `IN_MUX` 边界端口。
* `pinmux_exceptions.sdc`：
* 对静态配置端口和 Strap 旁路设置假路径。保持和保存控制需做锁存器时序检查。
* 对双向 IO Cell 提供可选的 `I → PAD → C` 虚假环回断弧约束。
* **严禁**对动态业务数据（`IP_O → PAD`、`PAD → IP_I`、`IP_OE → PAD`）打 False Path。



### 8.3 低功耗 UPF（`out/upf/pinmux_upf_fragment.upf`）

1. **端口供电属性**：全片 `PAD` 自动生成 `set_port_attributes -ports {PAD_xxx} -related_supply {IO_Supply_Net}`。
2. **多电源轨互联**：依据 `05_IoBanks` 与 `pad_tech.yaml.supply_pins` 生成全部 IO Cell 的 `connect_supply_net`。
3. **域出口保存与隔离**。UPF 对保持使能钳 1，其余上游控制钳 0。常开模块先保存最终控制，padring 再执行极性转换。PMU 顺序和锁存器时序见 [集成说明](INTEGRATION.md)。

### 8.4 验证、封装与 PCB 交接（`out/verify/`, `out/pkg_pcb/`）

* **形式与仿真验证**。生成 `formal_conn_func.csv`、各测试模式真值表及硬件安全检查器。冒烟骨架未连接 DUT，仅输出 SKIP。外部 CSR 联合仿真见 [集成说明](INTEGRATION.md)。
* **封装与 PCB**：
* `pkg_pinmap.csv`（支持 `diff-pkg` 双向回读核对）、`ibis_map.csv`（直连 SI/PI 仿真）。
* `pcb_symbol_pins.csv`（按 `IO_Bank` / Analog / PG 自动拆 Part 并映射标准 Pin Type，直导 OrCAD / Altium / Allegro / KiCad）。
* `hw_pinout_guide.xlsx`（内置复用与复位默认态总表、Bootstrap 风险专表、耐压/真开漏/模拟隔离提示专表）。



---

## 9. 顶层集成契约：`pinmux_manifest.yaml`（v1.2 Schema）

该文件作为 `pinmux_gen` 对外唯一机器可读契约，供顶层 CRG、SDC、UPF 及芯片集成脚本消费。

```yaml
schema_version: "1.2"
meta:
  chip_name: "soc_top"
  target: "asic"
  pkg_style: "wire_bond_single"
  tech_file: "pad_tech_asic.yaml"
  spec_sha256: "e3b0c44298fc1c149afbf4c8996fb924..."
  generated_by: "pinmux_gen v1.2.0"

# 1. 电源域与模块拓扑（同域配对 core + dft_bypass，按 CSR_Group 挂接寄存器）
domains:
  - name: "AON"
    core_module: "pinmux_core_aon"
    dft_bypass_module: "dft_pad_bypass_aon"
    csr_groups: ["AON"]
    pad_count: 24
    in_mux_signals: ["WKUP_UART_RX"]
  - name: "MAIN"
    core_module: "pinmux_core_main"
    dft_bypass_module: "dft_pad_bypass_main"
    csr_groups: ["MAIN_SEC", "MAIN_NS"]
    pad_count: 136
    in_mux_signals: ["UART0_RX", "SPI0_MISO"]

padring:
  top_module: "padring_asic"
  split_by_side: false
  pg_in_rtl: false
  dft_bypass_mode: "rtl_mux"
  has_soft_ret_aon: false
  bank_poc_nets:
    BANK0_1V8: { driver_cell: "u_poc_bank0", net_name: "bank0_1v8_poc_h", sink_count: 42 }

# 2. 时钟引脚与 CKMUX 索引（供顶层 CRG/SDC 绑定 create_clock 与 size_only）
clock_pins:
  - signal: "QSPI0_CLK"
    dir: "O"
    pads:
      - pad_name: "PAD_QSPI_CLK"
        has_mux: false
        func_idx: 0
        ckmux_inst: null
  - signal: "DFT_SCAN_CLK"
    dir: "I"
    dft_mode: "SCAN"
    pads:
      - pad_name: "PAD_GPIO0_0"
        passthrough_to_crg: true     # 纯直通零组合门

# 3. 逻辑信号到物理 Pad 索引（含展开端口名，供顶层连线与 SDC I/O Delay）
signal_to_pads:
  UART0_TX:
    owner_ip: "uart0"
    dir: "O"
    ip_ports: ["pin_uart0_tx_o"]
    is_clock: false
    is_od: false
    mappings:
      - { pad_name: "PAD_UART0_TX", domain: "MAIN", csr_group: "MAIN_NS", func_idx: 1, io_bank: "BANK0_1V8" }
  UART0_RX:
    owner_ip: "uart0"
    dir: "I"
    ip_ports: ["pin_uart0_rx_i"]
    idle_val: 1
    in_mux_reg: "IN_MUX_UART0_RX"
    mappings:
      - { pad_name: "PAD_UART0_RX", domain: "MAIN", csr_group: "MAIN_NS", func_idx: 1, io_bank: "BANK0_1V8" }
      - { pad_name: "PAD_GPIO1_2",  domain: "MAIN", csr_group: "MAIN_NS", func_idx: 3, io_bank: "BANK1_1V8" }

# 4. 模拟直通与跨域清单（供 chip_top 顶层连线与 UPF/LVS 检查）
analog_connections:
  - { pad_name: "PAD_USB0_DP", pad_kind: "ANA_DIRECT", analog_sig: "usb0_dp", io_bank: "BANK_USB", diff_pair: "USB0_D" }
  - { pad_name: "PAD_ADC_IN0", pad_kind: "ANA_MIXED",  analog_sig: "adc0_ch0", io_bank: "BANK_ANA", ana_en_domain: "AON", rst_ana_en: 0 }

# 5. 下游交付片段索引
artifacts:
  csr_rdl:
    AON:      "csr/pinmux_csr_aon.rdl"
    MAIN_SEC: "csr/pinmux_csr_main_sec.rdl"
    MAIN_NS:  "csr/pinmux_csr_main_ns.rdl"
  sdc:
    hier_prefix_var: "PINMUX_HIER_PREFIX"
    func_base: "sdc/pinmux_case_func_base.sdc"
    exceptions: "sdc/pinmux_exceptions.sdc"
    scenarios: { func_qspi_boot: "sdc/pinmux_case_func_qspi_boot.sdc" }
    dft_modes: { SCAN: "sdc/pinmux_case_scan.sdc", IDDQ: "sdc/pinmux_case_iddq.sdc" }
  upf:
    fragment: "upf/pinmux_upf_fragment.upf"
  pnr:
    innovus: "pnr/chip.io"
    icc2: "pnr/icc2_io_place.tcl"
    preserve_snps: "pnr/pinmux_preserve_snps.tcl"
    preserve_cdns: "pnr/pinmux_preserve_cdns.tcl"
  verify:
    formal_func: "verify/formal_conn_func.csv"
    formal_dft: { SCAN: "verify/formal_conn_scan.csv" }

```
