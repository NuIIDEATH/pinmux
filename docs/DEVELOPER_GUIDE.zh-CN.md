# pinmux_gen v1.4.0 开发文档

[English](DEVELOPER_GUIDE.md) | [简体中文](DEVELOPER_GUIDE.zh-CN.md) | [用户手册](USER_GUIDE.zh-CN.md) | [LLM 指南](LLM_GUIDE.md)

本文档面向 `pinmux_gen` 维护者与贡献者，说明编译器内部架构、单一真值源约束、核心数据契约、扩展流程与质量门禁。

---

## 1. 四段式编译器架构

`pinmux_gen` 采用严格的确定性前端编译器分层：

```text
Excel (.xlsx) / YAML (.yaml) + pad_tech_*.yaml (+ reg_layout.yaml)
    │
    ▼
[1. Parser]          src/pinmux_gen/parser.py (+ yaml_spec.py)
    │                仅做安全格式解析；禁止未捕获 ValueError 或死循环。
    │  PinmuxIR
    ▼
[2. Spec Linter]     src/pinmux_gen/linter.py
    │                静态结构/电气/DFT/低功耗/标识符检查，
    │                并在展开后校验 4 层 pinmux_ref_top 端口一致性。
    ▼
[3. Elaborator]      src/pinmux_gen/elaborator.py
    │                一次性求解全部派生决策并冻结。
    │  ElaboratedDesign（冻结 Pydantic 模型 + MappingProxyType）
    ▼
[4. Dumb Emitters]   src/pinmux_gen/emitters/*.py + csr_adapter.py
                     纯序列化输出；严禁二次推导业务规则。
```

### Dumb-Emitter AST 架构护栏

`tests/test_arch_guardrails.py` 使用 Python `ast` 扫描全部发射器（含 `csr_adapter.py`），禁止：
- 调用 `check_field_warl()`、`get_effective_field_width()`、`eval_bool_expr()`、`extract_expr_polarities()`。
- 调用 `.removeprefix("pd_")` 或 `.port_name("hold")`。
- 直接访问 `.effective_csr_tech` 或 `.timing_scenarios`。

新增派生逻辑必须统一收口到 **`elaborator.py`**（`ResolvedPadControl`、`ResolvedScenarioSelection`、`SymbolTable`、`ArtifactRegistry`），再由发射器只读消费。

---

## 2. 模块索引

| 模块 | 职责 |
| :--- | :--- |
| `src/pinmux_gen/ir.py` | Pydantic 数据模型（`TechConfig`、`GlobalConfig`、`Pad`、`IoCellDef`、`PhysCellDef`、`PinmuxIR`）与公共校验函数（`check_field_warl`、`get_effective_field_width`） |
| `src/pinmux_gen/utils.py` | 安全整数 / SV 字面量解析、`ceil_log2`、`SV_KEYWORDS`、`RDL_KEYWORDS`、手写递归下降 `eval_bool_expr`（禁用 `eval()`）、确定性 `.xlsx` 时间戳归一化、`write_text_file`（LF 换行）、SHA-256 |
| `src/pinmux_gen/parser.py` | 解析 `.xlsx`/`.yaml`、`pad_tech_*.yaml`、`reg_layout.yaml`；校验 `bump_origin_offset`；构建 `InMux`、`BankPocNet`、`DomainInfo`、`ClockPinInfo` |
| `src/pinmux_gen/yaml_spec.py` | 无损 Excel ↔ YAML 互转（`schema_version: "1.0"`）；拦截重复及大小写碰撞表头 |
| `src/pinmux_gen/linter.py` | 全部 `E_*` / `W_*` 规则、数值型 `Ext_Max_Voltage`、`E_PACK_CROSS_DOMAIN`、`pinmux_ret_aon` 保留端口碰撞（含 `analog_sig`）、以及 `pinmux_ref_top` / 域 wrapper 跨层端口一致性检查 |
| `src/pinmux_gen/elaborator.py` | 生成冻结的 `ElaboratedDesign`、`ArtifactRegistry`、预求解 `sdc_cases`、`scenario_selections` 与 `ResolvedPadControl` |
| `src/pinmux_gen/publication.py` | `TARGETS`、`source_digest()`（包含 `src/pinmux_gen/assets/*`）、临时目录暂存、原子发布、`.pinmux-files.json` 防篡改与回滚 |
| `src/pinmux_gen/csr_adapter.py` | SystemRDL 2.0 导出（含 WARL 裁剪）与外部 `csr_gen` 调用（`sys.executable` 回退） |
| `src/pinmux_gen/spec_diff.py` | 两份规格语义 ECO/ABI 对比（遇 `parse_errors` 快失败；Markdown 转义 `|`） |
| `src/pinmux_gen/pkg_diff.py` | 封装回传 ballmap CSV 校验（`NC` 防浮空与 `pull_ports` 对齐） |
| `src/pinmux_gen/template_gen.py` | 生成标准 7 表 Excel 模板及隐藏 `_Enums` 下拉表 |
| `src/pinmux_gen/cli.py` | Click CLI 入口（`init-excel`、`lint`、`gen`、`diff-pkg`、`diff-spec`、`yaml2excel`、`excel2yaml`） |

### 发射器（`src/pinmux_gen/emitters/`）

| 发射器 | 产物 |
| :--- | :--- |
| `rtl.py` | `pinmux_pkg.sv`、`pinmux_core_*.sv`、`dft_pad_bypass_*.sv`、`pinmux_ret_aon.sv`、`padring_*.sv` |
| `wrappers.py` | `pinmux_domain_<dom>_wrap.sv`、`pinmux_ref_top.sv`（`_split_aon_port` 使用 `rsplit` + `known_pad_lowers` + 外部端口冲突检测） |
| `sdc.py` | 三方言 SDC、`expand_sdc_static()` 及单源常量 `SDC_DIALECTS`、`SDC_SUBST_VARS`、`SDC_STRIP_MARKERS` |
| `upf.py` | IEEE 1801 UPF 2.1 / 1.0 片段（含成对剥离标记与 `collect_upf_contract()` 单一数据源） |
| `pnr.py` | `chip.io` / `innovus_bump.tcl`、`innovus_check.tcl`、`icc2_io_place.tcl`、`pinmux_preserve_{snps,cdns}.tcl` |
| `verify.py` | `formal_conn_*.csv`、`pinmux_safety_assertions.sv`、`tb_pinmux_smoke.sv`、`jg_conn.tcl`、`jg_conn_map.csv`（2 行 `CONNECTION` + `,COND_EXPR,`）、`jg_fpv.tcl`、`jg_superlint.tcl` |
| `sw.py` | `<chip>_pinmux.h`（32/64-bit `ULL` 掩码、消费 `scenario_selections` 的分场景表）、`<chip>_pinctrl.dtsi`（`KEEPER` → `bias-bus-hold;`、唯一 `*_alt_<pad>_<sig>` IN_MUX 节点） |
| `pkg_pcb.py` | `pkg_pinmap.csv`、`pcb_symbol_pins.csv`、`ibis_map.csv`、`hw_pinout_guide.xlsx`（含 `Ext_Max_Voltage`） |
| `html.py` | 单文件离线 `pinmux_viewer.html`（消费 `src/pinmux_gen/assets/viewer.{html,css,js}`，单遍 `re.sub`，动态数据禁用 `innerHTML`） |
| `manifest.py` | `pinmux_manifest.yaml`（schema `1.4`，含 `upf_contract` 与 `artifacts.upf` 元数据） |

---

## 3. 核心契约

### 3.1 字节级确定性

- 文本文件统一经 `write_text_file()` 输出（LF 换行）。
- `.xlsx` 统一经 `save_workbook_deterministic()` 保存（固定 ZIP 时间戳）。
- 所有 dict/set 遍历输出前必须排序，确保 RTL 端口、CSR、JSON、YAML、CSV 顺序稳定。
- 禁止在产物中写入当前时间戳或随机 ID。
- `source_digest()` 同时覆盖 `src/pinmux_gen/` 下全部 `*.py` 与 `assets/*.{html,css,js}`。

### 3.2 三方言静态 SDC 契约

全部 `out/sdc/*.sdc` 严格采用四段式结构：
1. 头部 Banner，末尾含 `# Compatible with Synopsys / Cadence / Vivado`。
2. `# @pinmux_preamble_begin` ... `# @pinmux_preamble_end`（归一化 `PINMUX_HIER_PREFIX` 与 `PINMUX_PADRING_INST`，并及时 `unset -nocomplain _pmx_tmp`）。
3. 纯静态约束主体：仅允许注释、空行、`set_case_analysis`、`set_false_path -through`，且**所有** `get_pins -quiet "..."` 路径均以双引号包裹并保留总线转义（`\[0\]`、`\[*\]`）。
4. `# @pinmux_epilogue_begin` ... `# @pinmux_epilogue_end`（`unset -nocomplain _pmx_hp _pmx_padring`）。

`pinmux_manifest.yaml`（`schema_version: "1.4"`）在 `artifacts.sdc` 下直接引用 `sdc.py` 的 `SDC_SUBST_VARS`、`SDC_STRIP_MARKERS`、`SDC_DIALECTS`，并在 `artifacts.upf` 与顶层 `upf_contract` 下直接引用 `upf.py` 的 `UPF_SUBST_VARS`、`UPF_STRIP_MARKERS` 与 `collect_upf_contract()`。

### 3.3 Flip-Chip Bump 坐标契约

- Spec 中的 `Bump_Coord` 统一为 **bump 几何中心** `(cx, cy)`。
- `TechConfig.bump_origin_offset = (dx, dy)`（有限数二元组校验，默认 `(0.0, 0.0)`）仅用于换算 **ICC2** `create_bump -origin {cx+dx cy+dy}`。
- **Innovus** `innovus_bump.tcl` 保持输出 `-location {cx cy}`。
- **Innovus** `innovus_check.tcl` 依次查 `.center` → `.bbox` 中点（支持扁平与嵌套格式）→ `.location`，严格校验数值双精度与 `< 1e-3` 容差，三者皆无时 fail-closed 返回 `0`。

### 3.4 硬件安全不变量（S1–S4）

- **S1**：POR 与休眠期间无输出冲突或意外驱动。
- **S2**：模拟防贯通互锁（`ana_en == 1` 强制 `ie=0, oe=0, pull=0, od=0`）。
- **S3**：`MODE_ENTRY` 引脚在功能态恒为强制输入；`IE_OVR_*`、`OE_OVR_*` 与 `ANA_EN` 在 WARL/CSR/RTL 中静态裁剪。
- **S4**：DFT 优先级链严格满足 `IDDQ > SCAN > ATB > sleep > SW override > functional`。

---

## 4. 扩展指南

- **新增输出目标**：
  1. 在 `publication.py` 的 `TARGETS` 末尾注册目标名。
  2. 在 `elaborator.py` 的 `ArtifactRegistry` 中登记输出路径。
  3. 在 `emitters/` 下实现 `emit_<target>(target: ElaboratedDesign | PinmuxIR, out_dir)`。
  4. 接入 `cli.py:_generate()` 与 `emitters/manifest.py`。
  5. 补齐确定性、防篡改与 AST 护栏测试。
- **新增 Lint 规则**：
  - 原始规格检查放入 `linter.py` 对应 `_check_*` 函数。
  - 展开态 / 跨层检查放入 `_check_lowered_design()`。
  - 报错必须定位到 Sheet / 行号 / Pad 名，并配反向回归用例。

---

## 5. 测试与质量门禁

```bash
# 代码检查与格式化
ruff check src tests
ruff format --check src tests

# 前端查看器 JS 语法检查
node --check src/pinmux_gen/assets/viewer.js

# 全量测试（单测、四层漏斗、Hypothesis 属性暴搜、PeakRDL、Verilator、Icarus、tclsh、gcc）
pytest -p no:cacheprovider --import-mode=importlib -vv

# 可选：强制使用 Verilator 跑第四层硬件陷阱仿真
PINMUX_SIM=verilator pytest -p no:cacheprovider --import-mode=importlib tests/test_four_layer_funnel.py -k test_layer3 -vv
```

重点测试文件：
- `tests/test_arch_guardrails.py`：Dumb-Emitter AST 护栏与 `ElaboratedDesign` 冻结性验证。
- `tests/test_property_invariants.py`：Hypothesis 开关矩阵闭合、对抗性模糊测试、跨工具符号闭合（SDC、PnR、UPF、`jg_conn_map.csv`、Manifest）。
- `tests/test_hardware_invariants.py`：20k 随机向量仿真与变异击杀测试。
- `tests/test_scale_benchmark.py`：320+ 脚 SoC 编译耗时（`< 5.0s`）、字节级确定性、PeakRDL 与严格 Verilator `-Wall`。
- `tests/test_v140_final_closure.py`：v1.4.0 全部 P0/P1/P2 封版回归测试。
- `tests/_sim.py`：统一仿真器封装（`iverilog`、`verilator`、`xrun`、`vcs`、`questa`）。
