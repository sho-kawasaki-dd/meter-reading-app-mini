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
- `infeasibility_spike.py`: 必須条件の矛盾候補を 2 段階で抽出する計測
- `additional_spike.py`: 別スレッド・決定性・通信・差分・共存の追加検証
- `exe_entry.py`: PyInstaller A/B/C 配布一式と依存解決の起動入口
- `pyinstaller_spike.spec`: 製品と同じ onedir・UPX なしの 3 構成 spec
- `pyinstaller_spike.py`: 3 構成のビルド・Inno 圧縮・PE 解析・5 回計測
- `licensing_audit_spike.py`: A/C のネイティブ差分・SHA256・版情報・署名の採取
- `licensing_audit_report.json`: 5.9 Windows 成果物を対象に採取した 5.10 の実証録
- `installer_spike.iss`: `lzma2`・`SolidCompression=yes` の最小インストーラー
- `coexistence_spike.py`: PySide6・WeasyPrint・CP-SAT の共存確認
- `xlsx_spike.py`: xlsx の文字列・数式解釈と LibreOffice 変換確認
- `holiday_spike.py`: `jpholiday` の 3 年度祝日生成・公表値照合・通信拒否
- `determinism_compare.py`: Windows / Ubuntu / 開発 PC の決定性レポート比較
- `tests/test_architecture.py`: AST による import 境界などの検査

`problem.py` は Decimal の時間・換算値を、分または設定した最小単位の
整数へ厳密に変換します。最小単位で割り切れない値や非有限値は拒否します。

## 実行方法

試作内の境界・契約・架空データ・CP-SAT モデルの検査:

```powershell
uv run --with ortools==9.15.6755 --with jpholiday==1.0.3 `
  --with openpyxl==3.1.5 `
  pytest -c prototypes\sh_phase0\pytest.ini `
  -q prototypes\sh_phase0\tests
```

依存の import、モデル構築、最小問題の求解:

```powershell
uv run --with ortools==9.15.6755 --with jpholiday==1.0.3 `
  --with openpyxl==3.1.5 python -m prototypes.sh_phase0.exe_entry `
  --profile C `
  --scenario small
```

5.11 は 2026 年 4 月から 2029 年 3 月までをオフラインで生成し、内閣府が
公表済みの 2026・2027 年全日と名称を照合します。Python の監査フックで
DNS・接続・送信を拒否し、通信試行があれば失敗します。2028・2029 年の
未公表値は参考値とし、春分の日・秋分の日を含め利用者がカレンダーで編集できる
前提をレポートへ残します。

```powershell
uv run --with jpholiday==1.0.3 `
  python -m prototypes.sh_phase0.holiday_spike --require-pass `
  --output prototypes\sh_phase0\out\holiday-spike.json
```

5.12 は openpyxl へ値を代入した基準方式と、先頭の引用符・文字列型の明示・
`quotePrefix` を組み合わせた方式を比較します。`inspect` は `baseline` で
`=` 始まりの 2 セルだけが数式になり、それ以外の 3 方式に式要素がないこと、
すべての表示値が文字列、数値列が数値型のままであることを検査します。

```powershell
uv run --with openpyxl==3.1.5 `
  python -m prototypes.sh_phase0.xlsx_spike generate `
  --output-dir prototypes\sh_phase0\out\xlsx

uv run --with openpyxl==3.1.5 `
  python -m prototypes.sh_phase0.xlsx_spike inspect `
  (Get-ChildItem prototypes\sh_phase0\out\xlsx\*.xlsx).FullName
```

LibreOffice Calc での変換は Ubuntu の試作 workflow で 3 方式を CSV へ変換し、
数式として評価されていないことを自動検査します。先頭 CR はスプレッドシートの
仕様上、openpyxl の読込と LibreOffice の CSV 出力で LF へ正規化されます。
この改行正規化だけを記録上は許容し、それ以外の文字変更や数式評価は失敗とします。

30 人・2027 年 1 月の標準構成を、ワーカー数 4・10 秒上限で求解します。

```powershell
uv run --with ortools==9.15.6755 python -m prototypes.sh_phase0.benchmark `
  --scenario standard --workers 4 --trials 5 --time-limit 10 --require-g4
```

結果は既定で `prototypes\sh_phase0\out\benchmark.json` に保存されます。
`--require-g4` を付けると、いずれかの試行が求解不能・必須条件違反・
評価内訳不一致の場合に終了コード 1 になります。

5.5 の変形試料は `--scenario` で選びます。各試行の乱数シード、状態、
最初の実行可能解までの時間、求解・モデル構築・全体の時間、評価内訳、
不足区間、固定割当数、G4 の合否を同じ JSON 契約へ記録します。

```powershell
uv run --with ortools==9.15.6755 python -m prototypes.sh_phase0.benchmark `
  --scenario calendar_split --workers 4 --trials 5 --time-limit 10 `
  --require-g4 `
  --output prototypes\sh_phase0\out\benchmark-calendar-split.json

uv run --with ortools==9.15.6755 python -m prototypes.sh_phase0.benchmark `
  --scenario fixed_30_percent --workers 4 --trials 5 --time-limit 10 `
  --require-g4 `
  --output prototypes\sh_phase0\out\benchmark-fixed-30-percent.json

uv run --with ortools==9.15.6755 python -m prototypes.sh_phase0.benchmark `
  --scenario overstaffed --workers 4 --trials 5 --time-limit 10 `
  --require-g4 `
  --output prototypes\sh_phase0\out\benchmark-overstaffed.json

uv run --with ortools==9.15.6755 python -m prototypes.sh_phase0.benchmark `
  --scenario previous_unconfirmed --workers 4 --trials 5 --time-limit 10 `
  --require-g4 `
  --output prototypes\sh_phase0\out\benchmark-previous-unconfirmed.json
```

開発 PC のワーカー数 1・8 の参考計測は `--workers` だけを変え、標準構成の
5 回計測と同じ出力形式で保存します。

5.6 の 3 種類の矛盾試料は、まず仮定なしで `INFEASIBLE` を確認し、次に
ルール単位・ルール×人×日の 2 種類の粒度で仮定を付けて
`SufficientAssumptionsForInfeasibility()` の候補を比較します。

```powershell
uv run --with ortools==9.15.6755 `
  python -m prototypes.sh_phase0.infeasibility_spike `
  --workers 1 --time-limit 10 --require-pass `
  --output prototypes\sh_phase0\out\infeasibility.json
```

矛盾候補は確定ではなく候補です。1 段目が `UNKNOWN` の場合は 2 段目を実行
せず、結果を失敗として扱います。候補取得は仮定つきのモデルへすべての
必須条件をグループ単位で `only_enforce_if()` し、真の仮定を
`add_assumptions()` へ登録します。

5.7 の型検査は、試作専用の設定だけを使って `solver_spike.py` を strict で
検査します。OR-Tools の `Unknown` 伝播は境界用の小さなラッパーへ閉じ込め、
業務ロジックへ全体的な抑止を加えません。

```powershell
uv run --with ortools==9.15.6755 pyright -p prototypes\sh_phase0
```

カバレッジ計測は 3 人×7 日・乱数シード固定・単一ワーカーの専用テストを
使います。2 回の求解結果と、ソルバーから独立した評価器の結果が一致すること
まで確認します。

```powershell
uv run --with ortools==9.15.6755 pytest `
  -c prototypes\sh_phase0\pytest.ini `
  prototypes\sh_phase0\tests\test_solver_quality_spike.py `
  --cov=prototypes.sh_phase0.solver_spike --cov-report=term-missing
```

試作結果を踏まえ、利用者が 2026-12-11 に承認した製品基準は `solver/` を
Pyright strict、全 solver テストの行カバレッジ 90% 以上です。試作の専用
テスト単独の 60% は製品の採用ゲートではなく、型境界の量と到達困難分岐の
試験方法を決めるための計測値です。

5.8 の追加検証は、次のコマンドで `QApplication` を動かした状態での別スレッド
実行、メインスレッドからの `StopSearch()`、単一ワーカー・固定シード・決定的な
時間上限による 5 回の再現性、Python 監査フックと Windows の TCP / UDP 監視、
変更 3 件と欠勤 1 件の差分比較、2 通りの読込順での Qt・WeasyPrint・CP-SAT 共存
をまとめて計測します。

```powershell
uv run --with ortools==9.15.6755 python `
  -m prototypes.sh_phase0.additional_spike all `
  --output-dir prototypes\sh_phase0\out\additional
```

Windows では `QT_QPA_PLATFORM` を設定せず、Ubuntu で画面なし計測するときだけ
`offscreen` を指定します。評価値は 32-bit Qt `Signal(int)` の範囲を超えるため、
UI 通知では Python オブジェクトとして渡します。差分比較は影響セルを除いた
部分ヒント、ヒントなし、全基準案に 1 セル 10 億の変更罰則を加えた方式を比較
します。

決定性の `determinism` 単独実行も、5 回の状態・割当・独立評価が一致しない場合は
終了コード 1 になります。開発 PC とランナーの `additional.json` を比較するときは
OS 間の一致を必須とせず、次のコマンドで一致 / 不一致と割当 SHA-256 を記録します。

```powershell
python -m prototypes.sh_phase0.determinism_compare `
  --report development-pc=prototypes\sh_phase0\out\additional-development-pc\additional.json `
  --report windows=prototypes\sh_phase0\out\additional-windows\additional.json `
  --report ubuntu=prototypes\sh_phase0\out\additional-ubuntu\additional.json
```

5.9 の Windows A/B/C 試作は、PySide6・WeasyPrint・Pango を共通の A、
A に OR-Tools を加えた B、B に jpholiday・openpyxl を加えた C として
ビルドします。`WEASYPRINT_DLL_DIRECTORIES` に MSYS2 UCRT64 の `bin`
を指定し、Inno Setup 6.7.3 を用います。出力先は実行ごとに空の新規
ディレクトリにします。実行形式の PATH は `SH_PHASE0_RUNTIME_PATH`
へ指定し、ビルド側の `PATH` とは分離できます。

```powershell
$env:WEASYPRINT_DLL_DIRECTORIES = 'C:\msys64\ucrt64\bin'
$env:SH_PHASE0_RUNTIME_PATH = "$env:SystemRoot\System32;$env:SystemRoot"
uv run --with ortools==9.15.6755 --with jpholiday==1.0.3 `
  --with openpyxl==3.1.5 python -m prototypes.sh_phase0.pyinstaller_spike `
  --output-root prototypes\sh_phase0\out\pyinstaller-YYYYMMDD-HHMMSS `
  --runs 5
```

スクリプトは A/B/C の展開後サイズとパッケージ別内訳、Inno Setup
インストーラーサイズ、起動から OR-Tools import までと全体の 1 回目・
2〜5 回目、標準問題の独立評価結果、追加されるネイティブファイル、PE の
依存 DLL、実際に読み込まれた DLL のパス、実行環境ラベルを指定した JSON
レポートへ保存します。Windows ランナーでは `report.json`、ランナー成果物を
開発 PC へ展開した再計測では、次のように別名を指定してランナーの計測値を
残します。

```powershell
$env:SH_PHASE0_RUNTIME_PATH = "$env:SystemRoot\System32;$env:SystemRoot"
uv run --with ortools==9.15.6755 --with jpholiday==1.0.3 `
  --with openpyxl==3.1.5 python -m prototypes.sh_phase0.pyinstaller_spike `
  --output-root <ダウンロードした sh-phase0-windows-latest\pyinstaller> `
  --runs 5 --reuse-builds `
  --environment-label downloaded-runner-artifact-on-development-pc `
  --report-name development-pc-report.json
```

Microsoft Defender の影響は他の要因と分離していないため、1 回目と 2〜5
回目の実測差として報告し、スキャン単独の時間とはみなしません。

5.10 の監査は 5.9 の A/C 配布物へ `licensing_audit_spike.py` を適用し、
ネイティブ差分の相対パス、SHA256、ファイル版、Authenticode、署名者、
パッケージ帰属を `licensing-audit.json` に保存します。未知の帰属がある場合も
`unresolved` として残し、空欄や署名なしへ置き換えません。

```powershell
uv run python -m prototypes.sh_phase0.licensing_audit_spike `
  --base prototypes\sh_phase0\out\pyinstaller\A\dist-A\sh-phase0-A `
  --candidate prototypes\sh_phase0\out\pyinstaller\C\dist-C\sh-phase0-C `
  --base-label A `
  --candidate-label C `
  --source-artifact-id <run-id>/<commit> `
  --output prototypes\sh_phase0\out\pyinstaller\licensing-audit.json
```

Windows 版情報がないデータだけを非 Windows で採取するときは
`--skip-windows-metadata` を使います。正式な 5.10 の署名状態は Windows で
採取し、CI の 5.9 job も同じコマンドを実行します。

## 標準構成の試料

標準構成は 2027 年 1 月の 31 日で、元日と成人の日を含みます。
担当者は正社員型 22 人とパート型 8 人の計 30 人で、うち 1 人を月途中
入社とします。勤務種類は日勤・宿直・明休・明残・夜勤・公休・公出・有休・
半休 (午前・午後)・特休・研修・派遣応援の 13 種類です。必要人員は
30 分刻み 48 区間、前月の確定割当を固定入力として持ちます。

乱数シード `202701` で資格者の分布を固定します。計測時にシードを変える
場合も、人数・期間・勤務種類と架空性は維持します。必要人員は各日 48 区間
の一般人数と資格者最低人数の 2 系統です。平日の日勤帯は 8 人、休日・祝日は
5 人、夕方帯は 4〜5 人、夜間と早朝は 2 人で、2027-01-15 の 18:00〜19:00
を 8 人へ上書きします。受入応援は 2027-01-05・12・20 の 3 枠で、確定 2 枠・
未確定 1 枠、うち 2 枠は介護資格を指定します。

前月は 2026 年 12 月を架空の確定版として固定し、在籍する 29 人×31 日の
899 件を含めます。月途中入社の職員 22 は 2027 年 1 月 10 日からのみ在籍
します。正社員型 22 人は
公休数固定 14 人・就業時間下限上限 4 人・勤務日数下限上限 4 人です。
パート型 8 人は常設 4 人・希望日のみ 4 人で、月・週の上限時間を持ちます。
最大連勤 5 日、同一勤務種類の最大連続 3 日、宿直翌日の明休・明残、
夜勤翌日日勤禁止、新人 2 人の同時勤務禁止、新人への指導担当同行を含みます。

CP-SAT はまず目的関数なしで実行可能解を求め、その割当をヒントとして 2 段目
で既定の重み付き目的関数を求解します。2 段目の不足・超過・平準化などの
評価内訳は、`checker.py` の独立評価と完全一致しない場合に失敗します。

## GitHub Actions

[`.github/workflows/sh-phase0-spike.yml`](../../.github/workflows/sh-phase0-spike.yml)
は `workflow_dispatch` と
`feature/sh-phase0-tech-spike` への push でのみ起動し、必須チェックには
しません。Windows・Ubuntu で strict の型検査、小規模問題のカバレッジ計測、
依存解決 smoke test と計測を実行します。
Windows では MSYS2 の Pango と Inno Setup 6.7.3 を準備して、5.9 の
A/B/C onedir 試作をビルド・起動・圧縮・計測します。Ubuntu では LibreOffice
で xlsx を CSV へ変換します。5.9 は他の試作項目とは独立した job で実行し、
OR-Tools の `ortools/.libs` を欠落させないため artifact の hidden file も
含めて保存します。5.11 の祝日照合も Windows / Ubuntu の matrix で実行し、
試作 exe C の 5.9 実行結果へ同じ 3 年度レポートを埋め込みます。
matrix job の後に Windows / Ubuntu の決定性レポートを比較し、
環境ごとの状態・割当 SHA-256 と OS 間の一致 / 不一致を別 artifact へ保存します。
OS 間の不一致自体は失敗条件にしません。成果物の保存期間は 7 日です。

試作の成果物が成功しただけでは採用・G1〜G4 の合格を意味しません。各結果は
[SH-Phase 0 技術検証計画](../../docs/shift/SH-Phase0_技術検証計画.md)
へ根拠とともに記録し、利用者が判断します。
