# SH-Phase 0 技術検証用試作

このディレクトリは、シフト管理アプリで採用予定の OR-Tools CP-SAT・
`jpholiday`・`openpyxl` を検証するための試作です。製品コードではありません。
試料に含む担当者・勤務・設定はすべて架空であり、実在者や業務情報は使いません。

## 固定する版と対象範囲

- Python 3.13
- `ortools==9.15.6755`
- `jpholiday==1.0.3`
- `openpyxl==3.1.5`

試作は `uv run --with` で上記を一時的に追加し、`pyproject.toml` と
`uv.lock` を変更しません。`prototypes/` は wheel と
`packaging/source-files.txt` の対象外です。通常の Pyright・pytest・coverage
設定にも含めず、Ruff と試作内テストで直接検査します。生成物は `out/` に
出力し、Git へ含めません。

## 依存境界

製品で予定する `core`・`solver` の境界を次のファイルへ対応させています。

- `problem.py`: frozen dataclass の不変入力契約。標準ライブラリだけを使う
- `scenario.py`: 乱数シードを固定した架空の標準構成
- `checker.py`: `ortools` に依存しない独立評価器
- `solver_spike.py`: CP-SAT のモデル構築・求解。`ortools` の import はここだけ
- `benchmark.py`: 状態・時間・評価値・モデル規模の計測
- `exe_entry.py`: PyInstaller 配布一式と依存解決の起動入口
- `coexistence_spike.py`: PySide6・WeasyPrint・CP-SAT の共存確認
- `xlsx_spike.py`: xlsx の文字列・数式解釈と LibreOffice 変換確認
- `tests/test_architecture.py`: AST による import 境界などの検査

`problem.py` は Decimal の時間・換算値を、分または設定した最小単位の
整数へ厳密に変換します。最小単位で割り切れない値や非有限値は拒否します。

## 実行方法

試作内の境界・契約・架空データの検査:

```powershell
uv run pytest -c prototypes\sh_phase0\pytest.ini `
  -q prototypes\sh_phase0\tests
```

依存の import、モデル構築、最小問題の求解:

```powershell
uv run --with ortools==9.15.6755 --with jpholiday==1.0.3 `
  --with openpyxl==3.1.5 python -m prototypes.sh_phase0.exe_entry `
  --scenario small
```

30 人・2027 年 1 月の標準構成を、ワーカー数 4・10 秒上限で求解します。

```powershell
uv run --with ortools==9.15.6755 python -m prototypes.sh_phase0.benchmark `
  --scenario standard --workers 4 --trials 5 --time-limit 10
```

結果は既定で `prototypes\sh_phase0\out\benchmark.json` に保存されます。

## 標準構成の試料

標準構成は 2027 年 1 月の 31 日で、元日と成人の日を含みます。
担当者は正社員型 22 人とパート型 8 人の計 30 人で、うち 1 人を月途中
入社とします。勤務種類は日勤・宿直・明休・明残・夜勤・公休・公出・有休・
半休 (午前・午後)・特休・研修・派遣応援の 13 種類です。必要人員は
30 分刻み 48 区間、前月末の確定割当 1 件を固定入力として持ちます。

乱数シード `202701` で資格者の分布を固定します。計測時にシードを変える
場合も、人数・期間・勤務種類と架空性は維持します。

## GitHub Actions

`.github/workflows/sh-phase0-spike.yml` は `workflow_dispatch` と
`feature/sh-phase0-tech-spike` への push でのみ起動し、必須チェックには
しません。Windows・Ubuntu で依存解決 smoke test と計測を実行します。
Windows では PyInstaller の onedir 試作をビルドし、Ubuntu では LibreOffice
で xlsx を CSV へ変換します。成果物の保存期間は 7 日です。

試作の成果物が成功しただけでは採用・G1〜G4 の合格を意味しません。各結果は
[SH-Phase 0 技術検証計画](../../docs/shift/SH-Phase0_技術検証計画.md)
へ根拠とともに記録し、利用者が判断します。
