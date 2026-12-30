# pinmux_gen v1.4.0 用户手册

[English](USER_GUIDE.md) | [简体中文](USER_GUIDE.zh-CN.md) | [开发文档](DEVELOPER_GUIDE.zh-CN.md) | [LLM 指南](LLM_GUIDE.md)

`pinmux_gen` 是一个独立的 SoC **Pinmux 编译器**：以单份规格表（`.xlsx` 或 `.yaml`）和 Foundry IO 工艺库（`pad_tech_*.yaml`）为唯一真值源，完成静态 Linter 签核检查后，确定性地生成 RTL、SystemRDL/CSR、PnR、SDC、UPF、验证、封装、PCB、软件头文件与离线交互式 HTML 查看器。

---

## 1. 安装与环境准备

需要 **Python 3.10+**。

```bash
# 推荐：uv
uv venv && source .venv/bin/activate
uv pip install -e ".[dev]"

# 或 pip
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
```

可选外部工具（加入 `PATH` 即可自动启用对应验证/流程）：
- `verilator` / `iverilog` / `xrun` / `vcs` / `vsim`：RTL 严格 Lint 与仿真。
- `tclsh`：SDC、UPF、PnR 与 JasperGold Tcl 脚本干跑验证。
- `gcc`：对生成的 C99 头文件 `<chip>_pinmux.h` 做语法检查。
- `csr_gen`（或通过环境变量 `CSR_GEN_PATH` 指定）：配合 `--run-csr` 调用外部寄存器生成工具。

检查安装：

```bash
pinmux_gen --version
```

---

## 2. 命令行（CLI）参考

| 子命令 | 用途 |
| :--- | :--- |
| `init-excel` | 生成带隐藏 `_Enums` 下拉校验的标准 7 表 Excel 模板 |
| `lint` | 对 `.xlsx` 或 `.yaml` 规格执行静态 Spec Linter 签核检查 |
| `gen` | 编译规格并原子发布全部下游产物 |
| `diff-pkg` | 对比规格与封装厂回传的 ballmap CSV（防跨 Bank、差分拆分、浮空等） |
| `diff-spec` | 对比两份 `.xlsx` / `.yaml` 规格，分类输出 ABI / RTL / 物理低功耗变更 |
| `yaml2excel` | 将适合 LLM/Git 维护的 `pinmux_spec.yaml` 转为带样式的 7 表 `.xlsx` |
| `excel2yaml` | 将 7 表 `.xlsx` 导出为精简的 `.yaml` |

### 常用命令示例

```bash
# 1. 生成带示例数据的 Excel 模板
pinmux_gen init-excel --tech config/pad_tech_asic.yaml --out input/demo.xlsx --with-examples --force

# 2. 严格静态检查（warning 视为 error）
pinmux_gen lint --spec input/pinmux_spec.xlsx --tech config/pad_tech_asic.yaml --strict

# 3. 生成全量 ASIC 产物
pinmux_gen gen \
  --spec input/pinmux_spec.xlsx \
  --tech config/pad_tech_asic.yaml \
  --out out/asic \
  --targets all \
  --strict

# 4. 指定目标、自定义寄存器布局并调用外部 csr_gen
pinmux_gen gen \
  --spec input/pinmux_spec.xlsx \
  --tech config/pad_tech_asic.yaml \
  --reg-layout config/reg_layout.yaml \
  --out out/asic \
  --targets rtl,csr,wrappers,sw,sdc,upf,pnr,verify,pkg_pcb,html,manifest \
  --run-csr \
  --strict

# 5. FPGA 原型生成（与 ASIC CSR 布局字节级同构）
pinmux_gen gen \
  --spec input/pinmux_spec.xlsx \
  --tech config/pad_tech_fpga.yaml \
  --csr-tech config/pad_tech_asic.yaml \
  --out out/fpga \
  --targets rtl,csr,manifest \
  --strict

# 6. 多封装 bond-out 派生（读取 Ball_No_<pkg> 列，RTL/CSR 保持一致）
pinmux_gen gen \
  --spec input/pinmux_spec.xlsx \
  --tech config/pad_tech_asic.yaml \
  --pkg QFN64 \
  --out out/qfn64 \
  --targets all \
  --strict

# 7. 封装厂回传 ballmap 校验
pinmux_gen diff-pkg \
  --spec input/pinmux_spec.xlsx \
  --returned pkg_returned_ballmap.csv \
  --tech config/pad_tech_asic.yaml

# 8. 语义规格对比（CI 可加 --fail-on-abi-break 阻断 ABI 破坏变更）
pinmux_gen diff-spec \
  --old v1/pinmux_spec.xlsx \
  --new v2/pinmux_spec.yaml \
  --tech config/pad_tech_asic.yaml \
  --format markdown \
  --fail-on-abi-break

# 9. Excel 与 YAML 双向无损互转
pinmux_gen excel2yaml --spec input/pinmux_spec.xlsx --out input/pinmux_spec.yaml --force
pinmux_gen yaml2excel --yaml input/pinmux_spec.yaml --tech config/pad_tech_asic.yaml --out input/readable.xlsx --force
```

### 支持的 `--targets`

`rtl`、`csr`、`pnr`、`sdc`、`upf`、`verify`、`pkg_pcb`、`wrappers`、`sw`、`html`、`manifest`、`all`。

---

## 3. 输入规格说明

### 3.1 七表 Excel 工作簿（`pinmux_spec.xlsx`）

所有单元格必须为**字面量值**（运行前请将公式转为值）。

| 工作表 | 作用 | 关键列 / 配置 |
| :--- | :--- | :--- |
| `00_Global` | 全局开关 | `chip_name`、`max_func_num`、`split_by_domain`、`split_by_side`、`pkg_style`、`pg_in_rtl`、`dft_bypass_gen`、`default_oe_pol`、`reg_addr_step`、`aon_domains`、`upf_version`、`padring_inst`、`iso_ctrl_pattern` |
| `01_PinList` | 全片 Pad 清单（每行 1 颗） | `Ring_Order`、`Pad_Name`、`Pad_Kind`、`Ball_No`（或 `Ball_No_<pkg>`）、`Side`、`Ring_Row`、`Bump_Coord`、`IO_Bank`、`Power_Domain`、`CSR_Group`、`IO_Voltage`、`Cell_Type`、`Rst_*`、`Sleep_Mode`、`Hold_Ctrl`、可选 `Iso_Ctrl`、`Strap_Sig`、`Analog_Sig`、`Rst_Ana_En`、`Diff_Pair`、`Pad_Role`、`Signal_Class`、可选 `Ext_Max_Voltage`、`Func0..Func7` |
| `02_SignalAttr` | IP 信号属性 | `Signal_Name`、`Owner_IP`、`Dir`、`Idle_Val`、`OE_Pol`、`Is_Clock`、`Is_OD`、`Multi_Src_Mode`（`REG_SEL`/`PRI_ORDER`）、`Port_Style`（`expand`/`pack`） |
| `03_DftModes` | DFT 模式与优先级 | `Mode_Name`、`Priority`（数值越大优先级越高）、`Enable_Expr`、`Unused_Pad_Policy`、`Force_Ana_Off` |
| `04_DftPinMap` | 测试借用引脚映射 | `Mode_Name`、`Pad_Name`、`Dft_Role`（`SCAN_CLK/RST/IN/OUT/BI`、`MODE_ENTRY`、`ANA_FORCE`）、`Dft_Sig`、`Attr_Override` |
| `05_IoBanks` | IO 电源域 / Bank | `IO_Bank`、`IO_Supply_Net`、`IO_Ground_Net`、`Core_Supply_Net`、`Core_Ground_Net`、`Nominal_Voltage`、`Max_SSO_Ratio`、可选 `Vsel_Ctrl` |
| `06_TimingModes` | STA 场景锁定 | `Scenario_Name`、`Pad_Name`、`Lock_Func`、`Lock_InMux_Pad`、`Comment` |

### 3.2 YAML 规格（`pinmux_spec.yaml`）

`lint`、`gen`、`diff-pkg`、`diff-spec` 均支持直接传入 `.yaml`（`schema_version: "1.0"`）。允许的顶层键：
`schema_version`、`global`、`io_banks`、`signals`、`pads`、`dft_modes`、`dft_pin_maps`、`timing_modes`（兼容别名 `timing_scenarios`）。

常用简写：
- `funcs: [UART0_TX, "GPIO0[0]"]` 或 `funcs: {0: UART0_TX, 2: "GPIO0[0]"}`（含 `[` / `]` 的字符串需加引号）。
- `pkg_balls: {QFN64: "12", BGA144: "A3"}` 自动展开为 `Ball_No_QFN64` / `Ball_No_BGA144`。
- 省略的 `global` 字段自动回退默认值；省略 `reg_addr_step` 时会自动继承 `reg_layout.yaml` 的 `addr_step`（支持 64-bit 寄存器布局）。

---

## 4. 工艺库配置（`pad_tech_*.yaml`）

参考模板：[config/pad_tech_asic.yaml](../config/pad_tech_asic.yaml)、[config/pad_tech_fpga.yaml](../config/pad_tech_fpga.yaml)。

主要扩展能力：
- **方向敏感单元**：`module_ns` / `module_ew` 分别用于 `N/S` 与 `E/W` 边（如 `_H` / `_V` 单元），未填回退 `module`。
- **分立驱动强度脚**：`ports.ds_ports: ["DS1", "DS0"]`（MSB 在前，与 `ports.ds` 互斥）。
- **动态双压选择（`VSEL`/`MS`）**：`ports.vsel` 自动接入所属 Bank 的 `Vsel_Ctrl`。
- **双 Pad 单单元宏**：`dual_pad: true`，配合 `ports.pad_p` / `ports.pad_n` 与 `Pad_Role: P/N`（如晶振 `PXO`、差分 `PLVDS`）。
- **Flip-Chip Bump 坐标契约**：
  - Spec 中的 `Bump_Coord` 统一填写 **bump 几何中心** `(cx, cy)`。
  - 工艺库 `bump_origin_offset: [dx, dy]`（可放在顶层或 `meta:` 下，默认 `[0, 0]`）表示 **cell 原点相对几何中心的偏移**，用于 **ICC2** `create_bump -origin {cx+dx cy+dy}`（例如 `40×40` 左下角原点 bump 填 `[-20, -20]`）。
  - **Innovus** `innovus_bump.tcl` 始终输出中心坐标 `-location {cx cy}`（不加偏移）。
  - **Innovus** `innovus_check.tcl` 依次按 `.center` → `.bbox` 中点 → `.location` 校验 `(cx, cy)`，三者皆无或非数值时 fail-closed 返回 `0`。

---

## 5. 生成产物总览

| 目标 | 主要文件 | 说明 |
| :--- | :--- | :--- |
| `rtl` | `pinmux_pkg.sv`、`pinmux_core_<dom>.sv`、`dft_pad_bypass_<dom>.sv`、`pinmux_ret_aon.sv`、`padring_<target>.sv` | 四层 SystemVerilog，通过 Verilator `-Wall` |
| `wrappers` | `pinmux_ref_top.sv`、`pinmux_domain_<dom>_wrap.sv` | 开箱即用的集成顶层与域级 wrapper |
| `csr` | `pinmux_csr_<group>.rdl` | SystemRDL 2.0，带静态 WARL 裁剪 |
| `sw` | `<chip>_pinmux.h`、`<chip>_pinctrl.dtsi` | C99 头文件（32/64-bit 掩码、分场景表）与 Linux pinctrl DTSI |
| `sdc` | `pinmux_case_func_base.sdc`、`pinmux_case_<dft>.sdc`、`pinmux_case_func_<scen>.sdc`、`pinmux_exceptions.sdc` | 三方言通用（Synopsys / Cadence / Vivado）、全量双引号 `get_pins`、成对剥离标记 |
| `upf` | `pinmux_upf_fragment.upf` | IEEE 1801 UPF 2.1（可选 1.0） |
| `pnr` | `chip.io` / `innovus_bump.tcl`、`innovus_check.tcl`、`icc2_io_place.tcl`、`pinmux_preserve_{snps,cdns}.tcl` | 独立子系统集成时设 `PINMUX_SKIP_PHY_PORTS=1` 跳过 `ANA_DIRECT` |
| `verify` | `formal_conn_*.csv`、`pinmux_safety_assertions.sv`、`tb_pinmux_smoke.sv`、`jg_conn.tcl`、`jg_conn_map.csv`、`jg_fpv.tcl`、`jg_superlint.tcl` | 自检 smoke TB 与 JasperGold 套件（默认顶层 `pinmux_ref_top`） |
| `pkg_pcb` | `pkg_pinmap.csv`、`pcb_symbol_pins.csv`、`ibis_map.csv`、`hw_pinout_guide.xlsx` | 封装/PCB 交接文件（含 `Ext_Max_Voltage`） |
| `html` | `pinmux_viewer.html` | 零依赖离线交互式 Die Ring 与 CSR 查看器 |
| `manifest` | `pinmux_manifest.yaml`（schema `1.4`） | 顶层集成契约、`upf_contract`、`scenario_selections`、`artifacts.{sdc,upf}` 元数据与 `provenance` 哈希 |

---

## 6. 安全发布、SDC 集成与常见问题

### 原子发布与防篡改保护

- `gen` 先在临时目录中完成全部生成，再原子发布到目标目录。
- `.pinmux-files.json` 记录全部受管文件的 SHA-256。若受管文件被手工修改，重新运行 `gen` 会**拒绝覆盖**；非受管的用户自建文件会完整保留。

### 静态 SDC 展开（对接 `soc_sdc` / Vivado Managed XDC）

全部 `out/sdc/*.sdc` 均使用成对剥离标记（`# @pinmux_preamble_begin` / `_end`、`# @pinmux_epilogue_begin` / `_end`）及双引号包裹的 `get_pins -quiet "..."`。
- **独立 Tcl 加载**：先设置 `PINMUX_HIER_PREFIX` / `PINMUX_PADRING_INST` 再 `source`（Vivado 下使用 `read_xdc -unmanaged`）。
- **静态展开（Managed XDC / MMMC）**：剥离上述标记块并将 `${_pmx_hp}` / `${_pmx_padring}` 替换为字面量路径（可参考 `pinmux_gen.emitters.sdc.expand_sdc_static`）。

### 常见报错排查

| 报错 / 现象 | 原因与处理 |
| :--- | :--- |
| `E_PACK_CROSS_DOMAIN` | `split_by_domain=true` 下 `Port_Style=pack` 总线跨越多个 `Power_Domain`。改为 `expand` 或拆分总线名。 |
| `E_EXT_VOLTAGE_UNSAFE` | `Ext_Max_Voltage` 超过单元耐压（或非 fail-safe 单元外部上拉高于 IO 电压）。改用耐压 fail-safe 单元。 |
| `E_MODE_ENTRY` / 自锁死 | `Enable_Expr` 引用的输入脚未标 `Dft_Role=MODE_ENTRY`。补标 `MODE_ENTRY`。 |
| `E_IDENT_COLLISION` | 标识符重名/大小写碰撞、占用 `pinmux_ret_aon` 保留端口（`clk`/`rst_n`），或 `pinmux_ref_top` 跨层端口位宽/方向冲突。修改冲突命名。 |
| `Invalid bump_origin_offset` | 必须为长度 2 的数值列表 `[dx, dy]`（禁止布尔值、字符串、`NaN`、`Inf`）。 |
| 重跑 `gen` 拒绝覆盖 | 输出目录中有受管文件被手工修改。还原/删除该文件，或更换 `--out` 目录。 |
