# anchor —— 语言角主持资料生成包

两个自包含的 WorkBuddy 技能包，做同一件事的两种语言版本：为「≤10 人、90 分钟」的
平等讨论生成可直接朗读的主持脚本。

| 包 | 语言 | 考试体系 |
| --- | --- | --- |
| `anchor-french` | 法语 | DELF / DALF（B1–C2） |
| `anchor-spanish` | 西班牙语 | DELE（B1–C2） |

## 结构

```text
anchor/
├── anchor-french/          法语包（SKILL.md + assets + references + scripts）
├── anchor-spanish/         西语包（同上）
├── anchor_core/            引擎主源：五份 corner_*.py + 两份 schema
└── tools/
    ├── sync_core.py        主源 → 各包 scripts/（--check 拦漂移）
    ├── parity_check.py     双生包一致性：字节 / 节骨架 / 配置形状
    └── verify_all.py       一键闸门：上面这些 + ruff / ty / rumdl / 行尾 / 表格
```

## 单一真源

`anchor_core/` 是唯一可编辑的引擎副本。两个包里的 `corner_config.py`、
`corner_skill.py`、`corner_audit.py`、`corner_bank.py`、`corner_pdf.py` 与两份
`schema.v1.json` 全部由 `tools/sync_core.py` 拷贝过去，必须逐字节相同。

每个包只有 `scripts/identity.py` 是独有的：包名、语言键、配置文件名、PDF 页眉表。

```bash
# 在仓库根执行
python tools/sync_core.py            # 主源 → 两个包
python tools/sync_core.py --check    # 只比对，不写盘
python tools/parity_check.py         # 两包一致性与配置形状
python tools/verify_all.py           # 全部门禁，末尾给摘要
```

改引擎只改 `anchor_core/scripts/`，然后同步；直接改包内副本会被 `--check` 拦下。

## 包内自检

```bash
cd anchor-french                          # 或 anchor-spanish
python scripts/corner_config.py           # 加载并校验 assets/*-corner-config.json
python scripts/corner_bank.py check       # 校验 assets/questions/ 下全部题库
python scripts/corner_audit.py            # schema / 身份 / 文档 ↔ 配置 / 纯度
python scripts/corner_skill.py selftest   # intake 状态机自检
```

`corner_pdf.py` 的朗读版 PDF 需要 PATH 上有 `typst`；缺它时只影响 PDF，不影响 md。

## 运行期状态

城市 / 场馆与「上次选择」写在包外，默认 `~/.workbuddy/anchor-state/`，可用
`CORNER_STATE_DIR` 覆盖。`assets/` 里不出现状态文件 —— 整包会被同步到宿主技能目录。
