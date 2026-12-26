# pinmux_gen

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)

`pinmux_gen` 是一款面向 SoC 芯片设计的 **Pinmux 编译器**。它以单一真值源（7-Sheet Excel 规格表 + 工艺 IO 库 YAML）为输入，经过静态 Spec Linter 门禁检查后，确定性地生成覆盖芯片前后端、验证、封装与硬件团队的全部下游交付产物。

---

## 1.2.1 升级注意事项

请按 [集成说明](INTEGRATION.md) 将 `pinmux_ret_aon` 接在隔离与 padring 之间，并为需要隔离的域提供独立的 `pmu_save_<domain>`。自定义物理工艺库须为供电脚声明 `supply_roles`。交错双排、POC 接线与实际数据库核对见同一文档。

本次交付的 ASIC 产物位于 `out/`，FPGA 产物位于 `out-fpga/`。示例命令可使用其他独立目录。生成器记录输入及产物摘要，拒绝覆盖本地修改的受管文件。旧版审计及修复记录见 [AUDIT.md](AUDIT.md)。

## 核心特性

- **单一真值源（SSOT）**：一份 `pinmux_spec.xlsx` + `pad_tech_*.yaml` 驱动全部产物，支持 `init-excel` 自动生成带隐藏 `_Enums` 下拉校验的标准模板。
- **静态 Spec Linter 门禁**：内置数十项结构、电气、DFT、时钟与低功耗规则（如自锁死 `MODE_ENTRY` 检查、POC 供电域驱动检查、Strap 复位安全、NC 防浮空、SSO 电源地配比、跨 Bank Breaker、标识符碰撞等），支持 `--strict` 零警告门禁。
- **四层解耦 SystemVerilog RTL**：
  - `pinmux_pkg.sv`：全局枚举与参数包。
  - `pinmux_core_{domain}.sv`：按电源域拆分的纯功能复用、输入资格门控、多源 `IN_MUX`（`REG_SEL` / `PRI_ORDER`）、`CKMUX` 平衡二叉树、虚拟/原生开漏（OD）与 Strap 直通。
  - `dft_pad_bypass_{domain}.sv`：按优先级仲裁的 6 级覆写链（IDDQ > SCAN > ATB > 休眠保持 > 软件覆写 > 正常功能）与模拟防漏电互锁，支持复合布尔 `Enable_Expr`、多 Pad 共享 DFT 信号、`rtl_mux` / `port_hook` 两种模式，以及动态 `SLEEP_MODE` 与硬件 `RTE` / DFT 穿透控制。
  - `padring_{target}.sv`（及可选 `pinmux_ret_aon.sv`）：支持 `split_by_side` 跨边 POC 线网自动升格、`pg_in_rtl` 开关、全极性（`active: low/high`）适配与 `tie_offs` 绑定；严格通过 Verilator `-Wall` 零 `UNDRIVEN`/`UNUSEDSIGNAL` 检查。
- **SystemRDL 2.0 寄存器输出与 ASIC/FPGA 同构**：
  - 按 `CSR_Group` 生成标准 `.rdl`（兼容 PeakRDL 及自定义外部 `csr_gen`），内置 WARL 静态裁剪、SystemRDL 保留字转义、动态 `DS` 位宽匹配与共享 `sleep_mode_e` 枚举。
  - 支持 `--tech pad_tech_fpga.yaml --csr-tech pad_tech_asic.yaml`，在不改 Spec 的前提下实现 FPGA 原型与 ASIC 寄存器布局逐字节一致。
- **全流程后端与签核产物**：
  - **Portable SDC**：基础功能约束、静态配置/Strap `-through` 假路径、DFT 与多场景 `case_analysis`。
  - **UPF 片段**：默认输出 IEEE 1801 UPF 2.1（`set_port_attributes -driver_supply/-receiver_supply`、`connect_supply_net`、带 `-location parent -isolation_supply_set SS_AON` 与独立隔离信号的 `set_isolation`），并支持通过 `upf_version=1.0` 切换至 UPF 1.0。
  - **PnR 脚本**：Synopsys（ICC2/DC）与 Cadence（Innovus/Genus Common UI）纯净方言分离的保序/保护脚本（`synth` 阶段 `dont_touch` + `ungroup` 保护，`pnr` 阶段 `size_only`），支持 `wire_bond_single` / `wire_bond_staggered` / `flip_chip`。
  - **Formal 验证表**：功能与各 DFT 模式的点对点连接真值表 CSV，以及自动生成的 `verify/pinmux_safety_assertions.sv`（S1–S4 硬件安全不变量检查器，兼容 `iverilog` 与 `FORMAL`）。
  - **封装与硬件交付**：`pkg_pinmap.csv`、`pcb_symbol_pins.csv`、`ibis_map.csv`、`hw_pinout_guide.xlsx` 及封装厂回传球号 `diff-pkg` 安全比对（拦截跨 Bank、拆散差分对、改动模拟脚、重复球号等）。
- **字节级确定性**：连续生成的所有产物（包括 `.xlsx`）SHA256 逐字节完全一致，避免无意义的 Git diff 噪音。

---

## 编译流水线

```text
pinmux_spec.xlsx + pad_tech_*.yaml (+ reg_layout.yaml)
                        │
                        ▼
               Parser & Normalized IR
                        │
                        ▼
               Spec Linter (--strict)
                        │
                        ▼
           Elaborator (ElaboratedDesign)
                        │
   ┌──────┬──────┬──────┼──────┬──────┬─────────┬──────────┐
   ▼      ▼      ▼      ▼      ▼      ▼         ▼          ▼
  RTL    CSR    PnR    SDC    UPF   Verify   Pkg/PCB   Manifest
 (.sv)  (.rdl) (.io/  (.sdc) (.upf) (.csv)  (.csv/     (.yaml)
                .tcl)                        .xlsx)
```

---

## 快速开始

### 1. 安装

推荐使用 Python 3.10+ 虚拟环境（支持 `uv` 或 `pip`）：

```bash
# 使用 uv
uv venv && source .venv/bin/activate
uv pip install -e ".[dev]"

# 或使用 pip
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
```

### 2. 生成标准 Excel 模板

仓库已有 `input/pinmux_spec.xlsx`。如需另建示例，可执行以下命令。

```bash
pinmux_gen init-excel \
  --tech config/pad_tech_asic.yaml \
  --out input/pinmux_demo.xlsx \
  --with-examples
```

### 3. 静态 Linter 检查

```bash
pinmux_gen lint \
  --spec input/pinmux_spec.xlsx \
  --tech config/pad_tech_asic.yaml \
  --strict
```

### 4. 一键生成全套产物（ASIC）

```bash
pinmux_gen gen \
  --spec input/pinmux_spec.xlsx \
  --tech config/pad_tech_asic.yaml \
  --out out/asic \
  --targets all \
  --strict
```

> 可选参数：
> - `--reg-layout config/reg_layout.yaml`：自定义寄存器字段布局（省略时使用内置标准 11 字段布局）。
> - `--targets rtl,csr,pnr,sdc,upf,verify,pkg_pcb,manifest`：按需选择输出目标。
> - `--run-csr`：自动调用外部 CSR 生成器（按 `reg_layout.yaml` → 环境变量 `CSR_GEN_PATH` → `PATH` 中 `csr_gen` → `python3 -m csr_gen` 顺序解析）。

### 5. FPGA 原型生成（保持与 ASIC 寄存器同构）

```bash
pinmux_gen gen \
  --spec input/pinmux_spec.xlsx \
  --tech config/pad_tech_fpga.yaml \
  --csr-tech config/pad_tech_asic.yaml \
  --out out/fpga \
  --targets rtl,csr,manifest \
  --strict
```

### 6. 封装厂回传 Ballmap 校验

```bash
pinmux_gen diff-pkg \
  --spec input/pinmux_spec.xlsx \
  --returned pkg_returned_ballmap.csv \
  --tech config/pad_tech_asic.yaml
```

---

## 输入规格说明

`pinmux_spec.xlsx` 包含 7 张标准工作表（以及用于下拉菜单的隐藏表 `_Enums`）：

| Sheet | 用途 |
| :--- | :--- |
| `00_Global` | 芯片名、最大复用档位、分域/分边开关、封装样式、DFT 模式与 AON 域列表 |
| `01_PinList` | 全片 Pad 清单（含数字、模拟、PG、POC、Corner、Breaker、复位态与 Func0~Func7） |
| `02_SignalAttr` | IP 信号方向、`Idle_Val`、时钟/开漏属性、多源 `IN_MUX` 策略与总线展开/打包风格 |
| `03_DftModes` | DFT 模式优先级、`Enable_Expr` 与未用脚安全策略 |
| `04_DftPinMap` | 各 DFT 模式下的测试脚角色（`SCAN_CLK/RST/IN/OUT/BI`、`MODE_ENTRY`、`ANA_FORCE`）与属性覆写 |
| `05_IoBanks` | IO Bank 供电轨、核心供电轨、电压与 SSO 限制 |
| `06_TimingModes` | STA 多场景时钟与复用锁定配置 |

工艺库配置示例位于 [config/pad_tech_asic.yaml](config/pad_tech_asic.yaml) 和 [config/pad_tech_fpga.yaml](config/pad_tech_fpga.yaml)，寄存器布局配置位于 [config/reg_layout.yaml](config/reg_layout.yaml)。

---

## 输出目录结构

```text
out/
├── pinmux_spec.snapshot.yaml          # 解析后的规范化规格快照
├── rtl/
│   ├── pinmux_pkg.sv
│   ├── pinmux_core_<domain>.sv
│   ├── dft_pad_bypass_<domain>.sv
│   ├── pinmux_ret_aon.sv              # 需要软保持、RTE 模拟或隔离前保存时生成
│   └── padring_<target>.sv            # split_by_side=true 时附带各边子模块
├── csr/
│   └── pinmux_csr_<group>.rdl         # SystemRDL 2.0 寄存器描述
├── pnr/
│   ├── chip.io                        # Innovus IO 约束（flip_chip 时替换为 innovus_bump.tcl）
│   ├── innovus_check.tcl               # ASIC 物理交接检查，需提供数据库回调
│   ├── icc2_io_place.tcl              # ICC2 IO 布局脚本
│   ├── pinmux_preserve_snps.tcl       # Synopsys 保护脚本
│   └── pinmux_preserve_cdns.tcl       # Cadence Common UI 保护脚本
├── sdc/
│   ├── pinmux_case_func_base.sdc
│   ├── pinmux_exceptions.sdc
│   ├── pinmux_case_<mode>.sdc
│   └── pinmux_case_func_<scenario>.sdc
├── upf/
│   └── pinmux_upf_fragment.upf
├── verify/
│   ├── formal_conn_func.csv
│   ├── formal_conn_<mode>.csv
│   ├── pinmux_safety_assertions.sv
│   └── tb_pinmux_smoke.sv
├── pkg_pcb/
│   ├── pkg_pinmap.csv
│   ├── pcb_symbol_pins.csv
│   ├── ibis_map.csv
│   └── hw_pinout_guide.xlsx
└── manifest/
    └── pinmux_manifest.yaml
```

---

## 测试与质量门禁

```bash
# 运行完整测试套件（含 4 层验证漏斗、PeakRDL、Verilator、Icarus Verilog 与 tclsh Dry-Run）
pytest -vv

# 代码风格检查
ruff check src tests
```

> 若本机未安装 `verilator`、`iverilog` 或 `tclsh`，对应依赖外部 EDA 工具的用例会自动跳过，其余 Python / PeakRDL 测试照常执行。

---

## 仓库目录

```text
.
├── config/                  # ASIC/FPGA 工艺库与寄存器布局示例 YAML
├── src/pinmux_gen/          # 核心编译器源码
│   ├── ir.py                # 数据模型与单一真值公共函数
│   ├── parser.py            # Excel/YAML 解析器
│   ├── linter.py            # 静态 Spec Linter
│   ├── elaborator.py        # 只读展开层（ElaboratedDesign 单一真值源）
│   ├── publication.py       # 暂存、摘要索引与原子发布/回滚
│   ├── csr_adapter.py       # SystemRDL 2.0 导出与外部 CSR 对接
│   ├── pkg_diff.py          # 封装回传 Ballmap 校验
│   ├── template_gen.py      # 7-Sheet Excel 模板生成器
│   ├── cli.py               # CLI 入口
│   └── emitters/            # RTL / PnR / SDC / UPF / Verify / PCB / Manifest 发射器
├── tests/                   # 单元测试、四层验证漏斗与专项回归测试
├── spec.md                  # 详细架构与规格说明文档
├── pyproject.toml
└── LICENSE
```

---

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。
