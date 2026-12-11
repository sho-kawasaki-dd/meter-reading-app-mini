# SH-Phase 0 技術検証 作業計画

- 作成日: 2026-12-11
- ステータス: 完了 (凍結、条件付き Go)
- 対象: シフト管理アプリの実装前に行う技術検証。OR-Tools CP-SAT・`jpholiday`・`openpyxl` を採用してよいか (Go / No-Go) を判定する。製品コードは変更しない
- 要件: [シフト管理アプリ要件定義](../シフト管理アプリ要件定義.md) 11 章 (SH-Phase 0)・3.1 節 (配置・依存境界)・5.2 節 (自動生成)・6 章 (CP-SAT モデル)・8 章 (出力)・9 章 (非機能・依存)
- 関連: [第三者ソフトウェア・対応ソース監査手順](../../../packaging/LICENSING_AUDIT_PROCEDURE.md)、[BM-Phase 0 技術検証](../../building_manager/implemented/BM-Phase0_文書整理・技術検証計画.md) (試作の進め方の前例)、[BM-Phase 7 配布](../../building_manager/BM-Phase7_配布作業計画.md) (実施中)
- ブランチ: `feature/sh-phase0-tech-spike` (1 PR)

## 1. 目的

SH-Phase 1 以降でシフト DB・マスタ・自動生成を実装する前に、要件定義で採用を決めた外部ライブラリが、本アプリの配布形態・CI・性能要件の下で使えるかを試作で確認する。結果は Go / No-Go として記録し、SH-Phase 1 に進むかを利用者が判断する。

1. OR-Tools CP-SAT: Windows / Ubuntu の CI での動作、PyInstaller への同梱、サイズ・初回の読込時間、同梱するネイティブバイナリがライセンス・対応ソースの監査に適合するか (Go / No-Go の判定項目)。
2. 30 人規模の問題の求解時間 (時間上限 10 秒) と、2 段階方式による矛盾要因の抽出。
3. `solver/` の型検査 (Pyright strict の可否) とカバレッジの基準。
4. `jpholiday` の同梱と祝日の生成、`openpyxl` で出力する xlsx の数式の無効化。
5. 後のフェーズのリスクを減らす追加検証: 別スレッドでの実行・進捗表示・中断、決定性、外部通信がないこと、差分の最小化、PySide6・WeasyPrint と同じプロセスでの共存。

## 2. 現状と前提

- 要件定義の未決事項は 2026-12-11 に解消した (10 章)。本書の作成時点では `src/shift_mini/`・シフト DB・登録契約はない。
- BM-Phase 7 (配布) は実施中である。本フェーズでは `packaging/`・`scripts/`・製品の PyInstaller spec と iss・必須 CI (`.github/workflows/ci.yml`) を変更しない。
- 試作で使う版は、2026-12-11 時点の PyPI の最新版に固定する。版を変える場合は理由と再計測の結果を記録する。

  | パッケージ | 版 | ライセンス (PyPI の表記) | 必須の依存 |
  | --- | --- | --- | --- |
  | `ortools` | 9.15.6755 | Apache 2.0 | `absl-py>=2.0.0`・`numpy>=2.0.2`・`pandas>=2.0.0`・`protobuf>=6.33.1,<6.34`・`typing-extensions>=4.12`・`immutabledict>=3.0.0` |
  | `jpholiday` | 1.0.3 | MIT | なし |
  | `openpyxl` | 3.1.5 | MIT | `et-xmlfile` |

  上の依存 (`typing-extensions` を除く) は現在の `uv.lock` に含まれていない。
- ortools の Windows 用 wheel (`ortools-9.15.6755-cp313-cp313-win_amd64.whl`。22.8MB、展開後約 80MB) を事前に確認した結果 (2026-12-11):
  - `ortools/.libs/` には `ortools.dll` (32.9MB)・`libprotobuf.dll` (12.9MB)・`libscip.dll` (12.2MB)・`highs.dll` (8.1MB)・`abseil_dll.dll`・`re2.dll`・`zlib1.dll`・`bz2.dll`・`libutf8_validity.dll` が入っている。wheel に含まれるライセンスファイルは ortools 本体の `LICENSE` だけで、同梱 DLL の第三者通知は含まれていない。
  - `ortools/sat/py.typed`・`ortools/sat/python/py.typed`・`cp_model_helper.pyi` がある。
  - 製品の配布物は MSYS2 由来の `_internal/zlib1.dll` を同梱している ([bundle-files.txt](../../../packaging/bundle-files.txt) 260 行目)。ortools の `zlib1.dll` と同じ名前である。
- 試作コードは `prototypes/sh_phase0/` に置いてコミットする。配布物 (wheel・[source-files.txt](../../../packaging/source-files.txt))、リポジトリの Pyright・pytest・coverage の対象外とする。Ruff はリポジトリ全体を対象とするため、`ruff check`・`ruff format --check` は試作も通す。
- 試料には架空のデータだけを使う。担当者名は「職員01」等の架空名とし、業務情報や実在の人名を使わない。生成物 (exe・インストーラー・xlsx・計測ログ) は `prototypes/sh_phase0/out/` に出力し、`.gitignore` で除外する。
- 試作用の GitHub Actions workflow は、BM-Phase 0 の前例 (`bm-phase0-pdf-spike.yml`) と同じく `workflow_dispatch` と本ブランチへの push だけで起動し、必須チェックにしない。成果物の保存期間は 7 日とする。
- Windows で Qt の画面を伴う確認をするときは `QT_QPA_PLATFORM=offscreen` を指定しない (Windows では異常終了する既知の問題がある)。offscreen は Ubuntu でだけ使う。
- 製品の実装は本書の範囲外である。試作のモデルは要件定義 6 章の制約の種類を一通り含むが、製品のモデルや契約の設計を確定するものではない。

## 3. 決定事項 (2026-12-11)

| # | 論点 | 決定 |
| --- | --- | --- |
| P1 | 依存の扱い | 試作では `uv run --with <パッケージ>==<版>` で一時的に使い、`pyproject.toml`・`uv.lock` を変更しない。現行のロックと共存できるかは一時的な作業ツリーで確認する (5.3)。採用する依存は、それを使う実装フェーズ (`jpholiday` は SH-Phase 1、`ortools` は SH-Phase 3、`openpyxl` は SH-Phase 4) で追加する |
| P2 | PyInstaller の同梱検証 | 最小構成の試作 exe を GitHub Actions の Windows ランナーでビルドする。サイズの増加は、構成を変えた試作 exe どうしを Inno Setup 6.7.3 で圧縮して比べる。製品のビルド設定は変えない |
| P3 | 依存を入れていない環境での確認 | Windows Sandbox / VM での起動は Go / No-Go の条件にしない。Windows ランナーで PATH を絞って起動する確認で代え、Sandbox / VM での確認は SH-Phase 6 (配布) に引き継ぐ |
| P4 | サイズ・初回読込時間の基準 | 数値の基準は設けない。計測値を記録し、利用者が判断する |
| P5 | 求解時間の基準環境 | 開発 PC (AMD Ryzen 7 5700U、8 コア 16 スレッド、メモリ 14GB) と GitHub Actions のランナー (Windows / Ubuntu、4 vCPU) で計測し、ワーカー数の上限を 4 として判定する |
| P6 | 30 人規模の試料 | 架空の標準構成 (5.4) を使う |
| P7 | xlsx の数式無効化の確認 | Microsoft Excel は利用者が実機で確認する。LibreOffice Calc は Ubuntu のランナーでヘッドレス変換して自動で確認する |
| P8 | 追加検証 | 別スレッドでの実行・進捗表示・中断、決定性、外部通信がないこと、差分の最小化、PySide6・WeasyPrint との共存を確認する (5.8) |
| P9 | PR の構成 | `feature/sh-phase0-tech-spike` の 1 つの PR に、本書・試作・結果の記録・要件定義への反映・本書の完了移動をまとめる |

## 4. 完了条件

### 4.1 Go / No-Go の判定項目

次の G1〜G4 をすべて満たす場合を Go とする。サイズと初回読込時間には数値の基準を設けず (P4)、計測値を見て利用者が判断する。

| # | 判定項目 | 合格の条件 |
| --- | --- | --- |
| G1 | 依存の解決と CI | Python 3.13 の Windows / Ubuntu ランナーと開発 PC で、`uv sync --locked` した環境に `--with` で 3 パッケージを加え、CP-SAT の求解ができる。一時的な作業ツリーで 3 パッケージを加えた `uv lock` が解決できる |
| G2 | PyInstaller への同梱 | 試作 exe が Windows ランナーで PATH を絞った状態で起動し、標準構成の問題を解ける。結果が評価器の必須条件の検査を通る。PySide6・WeasyPrint (Pango の DLL) と同じプロセスで、DLL の取り違えや異常終了がない |
| G3 | ライセンス・対応ソース | 追加されるネイティブバイナリの全件について、構成部品とライセンスを特定できる。GPLv3 での配布方針と両立しない部品がない (ある場合は除外・代替の手段を確認できる)。各部品の対応ソースとビルド条件を追跡する道筋がある |
| G4 | 求解時間 | 標準構成の問題を、ワーカー数 4・時間上限 10 秒で、開発 PC と Windows / Ubuntu のランナーの全試行で実行可能な案 (`OPTIMAL` または `FEASIBLE`) を得て、評価器の必須条件の検査を通る |

G3 は、配布に必要な監査を完了できる見込みがあるか (実現性) を判定するものであり、監査の完了を意味しない。監査の完了は SH-Phase 6 で行う。

No-Go の場合は SH-Phase 1 に進まない。原因と代替案 (例: 不要な DLL の除外、OR-Tools のソースからのビルド、他のソルバー) を記録して利用者に報告し、要件定義 (S26・9 章) の見直しを相談する。

### 4.2 その他の完了条件

1. 2 段階方式で、意図して仕込んだ矛盾の条件が候補として示されることを確認し、所要時間と制約を記録している (5.6)。
2. `solver/` の型検査とカバレッジの基準を決め、利用者の承認を得て要件定義 9 章に反映している (5.7)。
3. 追加検証の結果を記録している (5.8)。
4. 試作 exe で `jpholiday` の祝日を生成できる (5.11)。
5. xlsx の数式無効化の方式を決め、Excel (利用者の確認) と LibreOffice (自動) で確認している (5.12)。
6. 新規のスキップ・検査の無効化・閾値の引下げを行わず、必須 CI が成功している。

## 5. タスク

各タスクは、結果を確認して 6 章に記録してからチェックする。資産や試作が存在するだけでは完了としない。

### 5.1 事前準備

- [x] `main` が最新で作業ツリーがクリーンであることを確認し、`feature/sh-phase0-tech-spike` を作る。本書を最初のコミットに含める。
- [x] 要件定義の冒頭のステータスを「要件確定 (SH-Phase 0 着手)」に改め、11 章の SH-Phase 0 から本書へリンクする。
- [x] 全品質ゲート (`uv sync --locked`・`ruff check`・`ruff format --check`・`pyright`・`pytest --cov`・coverage の各閾値) を実行し、基準値 (成功・skip の件数、coverage) を 6.0 に記録する。

### 5.2 試作の準備

- [x] `prototypes/sh_phase0/` を作り、目的・実行方法・固定した版・対象外の扱い・架空データだけを使うことを記した `README.md` を置く。
- [x] `.gitignore` に `/prototypes/sh_phase0/out/` を追加する。
- [x] 試作のモジュールを製品の依存境界 (要件定義 3.1) にそろえて分ける。
  - `problem.py`: 不変の問題データ (frozen dataclass)。標準ライブラリだけを使う。Decimal の時間・換算値を、分・設定した最小単位の整数へ厳密に変換し、割り切れない値を拒否する。
  - `scenario.py`: 標準構成の試料を乱数シードを固定して生成する。
  - `checker.py`: ソルバーから独立した制約評価器 (純 Python)。ortools を import しない。
  - `solver_spike.py`: CP-SAT のモデル構築・求解。ortools を import するのはこのモジュールだけとする。
  - 計測・exe の入口・共存確認のスクリプト。
- [x] ortools を import するのが `solver_spike.py` だけであることを、AST を走査する試作内のテストで確認する。
- [x] `packaging/source-files.txt` に `prototypes/` が含まれないこと、wheel の対象パッケージが変わらないことを確認する。
- [x] 試作用の workflow `.github/workflows/sh-phase0-spike.yml` を追加する。Windows / Ubuntu の matrix で 5.3・5.5、Ubuntu で 5.12 の LibreOffice の変換を実行し、5.9 は独立した Windows job で exe をビルドする。

### 5.3 依存の解決と CI (G1)

- [x] 開発 PC と Windows / Ubuntu のランナーで、`uv sync --locked` の後に `uv run --with ortools==9.15.6755 --with jpholiday==1.0.3 --with openpyxl==3.1.5 python ...` で import と最小のモデルの求解ができることを確認する。
- [x] `git worktree` で一時的な作業ツリーを作り、3 パッケージを `uv add` して `uv lock` が解決できることを確認する。既存の固定版の変化 (numpy・tzdata・typing-extensions 等) と追加されるパッケージの一覧を 6.1 に記録し、作業ツリーを削除する。結果をコミットしない。
- [x] ortools が求める `protobuf<6.34` 等の上限付きの依存を記録し、将来の依存追加や更新で衝突しうる箇所を 7 章のリスクに反映する。

### 5.4 30 人規模の試料と CP-SAT モデルの試作

- [x] 標準構成の試料を作る。具体的な時刻・人数・件数は試作の `README.md` と 6.2 に記録する。
  - 対象月: 2027 年 1 月 (31 日。元日・成人の日を含む)。前月 (2026 年 12 月) の架空の確定版を固定値として与える。
  - 対象者 30 人: 正社員型 22 人 (公休数固定方式を中心に、就業時間・就業日数の方式も含める)、パート型 8 人 (常設 4 人・希望日のみ 4 人。月・週の上限時間あり)。月の途中で入社する 1 人を含める。
  - 勤務種類: 日勤・宿直 (24 時間。仮眠を必要人員に数える)・明休・明残・夜勤・公休・公出・有休・半休 (午前・午後)・特休・研修・派遣応援。
  - 必要人員: 平日・休日の 48 区間の基準人数 (宿直帯は毎日 2 人)、一部の時間帯の上限人数、属性 (資格) 保有者の最低人数、日付ごとの上書き 1 件。
  - 受入応援枠: 3 件 (確定 2 件・未確定 1 件、うち 1 件は属性を指定)。
  - 並び: 最大連勤日数、宿直の翌日は明休または明残、夜勤の翌日に日勤を禁止、同一勤務種類の最大連続数。
  - 資格・組合せ: 資格者に限る勤務種類、新人同士を同じ勤務に入れない、新人が入る勤務に指導担当を入れる。
  - 希望: 有休・特休・勤務不可 (終日と時間帯)、休み希望・勤務種類の希望 (優先度 高・中・低)、個人の勤務種類の選好。
- [x] 要件定義 6 章の構成でモデルを作る。
  - 在籍期間内の人 × 日 × 勤務種類の 0/1 変数と、人 × 日ごとの合計 1。
  - 30 分区間の充足: 前日開始の日付またぎ勤務 (当月 1 日は前月の確定版)・受入応援枠 (固定の供給量) を含め、不足量・超過量を 0 以上の整数変数とする。属性別の必要人数も同じ式で表す。
  - 月間条件 (分単位の整数)、`公休 + 公出 == 所定公休数`、パートの週上限 (前月を含む完全な 7 日間)、並び (日の窓と翌日への含意)、資格・組合せ (30 分区間の同時在館)。
  - 平準化: 就業時間の目標比と希望充足率を千分率の整数で表し、最大値・最小値の補助変数でレンジを表す。希望 0 件の正社員は希望充足率から除く。
  - 目的関数: 要件定義 6 章の優先順に沿った重み付き和。
  - 日付またぎ勤務の計上方式 (開始日一括・暦日按分) を切り替えられるようにする。
- [x] モデルの規模 (変数・制約の数) と構築時間を記録する。
- [x] ソルバーの結果を評価器で再評価し、必須条件を満たすこと、不足・超過・平準化の値がソルバーの評価値の内訳と一致することを確認する。不一致があれば原因 (モデルまたは評価器の誤り) を記録して直す。

### 5.5 求解時間 (G4)

- [x] 開発 PC で、ワーカー数 4・時間上限 10 秒・乱数シードを変えた 5 回の試行を行う。状態、最初の実行可能解までの時間、最終の評価値と内訳、不足のある区間数、モデル構築を含む全体の時間を記録する。
- [x] Windows / Ubuntu のランナーで同じ計測を行う。
- [x] 参考として、開発 PC でワーカー数 1・8 の場合も計測する。
- [x] 次の変形でも計測する: 暦日按分、セルの 30% を固定した再生成、必要人員を供給能力より多くした (不足が出る) 試料、前月が未確定 (前月の固定値なし) の試料。
- [x] G4 の合否を判定し、ワーカー数の上限の初期値の案 (4) が妥当かを記録する。

### 5.6 2 段階方式による矛盾要因の抽出

- [x] 必須条件どうしが矛盾する試料を 3 種類以上作る。例:
  - 有休の希望が多すぎて、公休数固定と在籍日数が両立しない。
  - 資格者に限る勤務種類を割り当てる必要があるが、その日に勤務できる資格者がいない。
  - 宿直の翌日の必須の続き (明休・明残) と、翌日の勤務不可・有休が両立しない。
- [x] 1 段目: 仮定なしで求解し、`INFEASIBLE` となることと所要時間を記録する。時間上限内に証明できない場合 (`UNKNOWN`) と区別する。
- [x] 2 段目: 必須条件のまとまり (ルール × 人 × 日 等) ごとに仮定のリテラルを付けたモデルを作り、`SufficientAssumptionsForInfeasibility()` で候補を得る。仕込んだ矛盾の条件が候補に含まれること、候補の件数、所要時間を記録する。
- [x] 2 段目で候補を得るための求解パラメータの制約 (ワーカー数・前処理等) を記録する。
- [x] まとまりの粒度と候補の件数の関係を比べ、利用者に示す単位の案を SH-Phase 3 の設計への入力として記録する。

### 5.7 `solver/` の型検査・カバレッジの基準

- [x] 試作専用の Pyright の設定を `prototypes/sh_phase0/` に置き、`uv run --with ortools==9.15.6755 pyright -p prototypes/sh_phase0` で `solver_spike.py` を strict で検査する。エラーの件数と種類 (ortools の型情報の不足に起因するもの等) を記録する。
- [x] strict を通すために必要な抑止 (`# pyright: ignore[...]`)・ラッパーの量を記録し、`solver/` を strict にするか standard にするかの案を作る。
- [x] 小規模な問題 (例: 3 人 × 7 日) で、乱数シードを固定した単一ワーカーの試作内テストを書き、`solver_spike.py` の行カバレッジを測る。到達しにくい分岐 (時間切れ・中断・`INFEASIBLE`) の検証方法を記録し、カバレッジ目標の案を作る。
- [x] 案を利用者に確認する。利用者が strict・行カバレッジ 90% を承認した (2026-12-11)。承認された基準は 5.13 で要件定義 9 章に反映する。

### 5.8 追加検証

- [x] 別スレッドでの実行: `QApplication` を動かした状態で、別スレッドで `CpSolver.Solve()` を実行する。解の通知 (コールバック) で経過時間と最良の評価値を UI 側へ渡せること、求解中のイベントループの応答性 (タイマーの遅れ) を記録する。メインスレッドから `StopSearch()` を呼び、中断までの時間と、その時点の最良案を取得できることを確認する。
- [x] 決定性: ワーカー数 1・乱数シード固定・決定的な時間上限 (`max_deterministic_time`) の条件で 5 回求解し、同じ割当になることを開発 PC と各ランナーで確認する。OS 間で一致するかも記録する (一致は必須としない)。
- [x] 外部通信: Python のソケット生成・接続を例外にする監視 (`sys.addaudithook` 等) を入れて求解し、通信の試みがないことを確認する。Python のフックではネイティブコードの通信を検出できないため、開発 PC で求解中のプロセスの TCP / UDP 接続 (`Get-NetTCPConnection`・`Get-NetUDPEndpoint`) がないことも確認する。
- [x] 差分の最小化: 基準の案に対し、希望 3 件の変更と 1 人の欠勤を加えて再生成する。ヒントなし・ヒント (`AddHint`) あり・ヒントと変更への罰則ありの 3 通りで、変更セル数・評価値・所要時間を比べる。
- [x] 共存: 同じプロセスで PySide6 (QtWidgets・QtCharts)・WeasyPrint (Pango の DLL) と ortools を、読込順を入れ替えて読み込み、求解と簡単な PDF 生成がどちらも成功することを確認する。開発環境と試作 exe の両方で、実際に読み込まれた `zlib1.dll` 等の同名 DLL のパスを記録する。

### 5.9 PyInstaller への同梱・サイズ・初回読込時間 (G2)

- [x] Windows ランナーで、製品と同じ onedir 形式・UPX なしの試作 exe を 3 種類ビルドする。
  - A (基準): PySide6 (QtWidgets・QtCharts)・WeasyPrint と Pango の DLL。
  - B: A に ortools を加えたもの。
  - C: B に `jpholiday`・`openpyxl` を加えたもの (5.8 の共存確認と 5.11・5.12 に使う)。
- [x] ortools の同梱に必要な設定 (`pyinstaller-hooks-contrib` のフックの有無、`--collect-*`・hidden import の要否、`ortools/.libs` の DLL の配置) を記録する。
- [x] `ortools.dll` が読み込む DLL (`libscip.dll`・`highs.dll` 等) を依存関係の解析で調べ、除外できるものがあるかを記録する。除外は解析結果と動作確認の両方で問題がない場合に限り試す。
- [x] 試作 exe を、PATH を `System32` 等に絞ったランナー上で起動し、標準構成の問題を解く。結果が評価器の必須条件の検査を通ることを確認する。
- [x] 展開後のサイズ (A・B・C とその差) と、ortools・numpy・pandas・protobuf 等のパッケージ別の内訳を記録する。
- [x] Inno Setup 6.7.3 (版を確認する) で、製品と同じ圧縮設定 (`Compression=lzma2`・`SolidCompression=yes`) の最小の iss から A・B・C のインストーラーを作り、サイズとその差を記録する。
- [x] 初回の読込時間: exe の起動から `ortools.sat.python.cp_model` の import 完了まで、および最初の求解の完了までの時間を、展開直後の 1 回目と 2〜5 回目に分けて、ランナーと開発 PC (成果物をダウンロードして実行) で計測する。Microsoft Defender のスキャンの影響があれば記録する。
- [x] G2 の合否を判定し、サイズ・初回読込時間の計測値を利用者に示す (P4)。

### 5.10 ライセンス・対応ソースの監査適合性 (G3)

- [x] 試作 exe C と A の差分にあたるネイティブバイナリ (`.dll`・`.pyd`) を、[監査手順](../../../packaging/LICENSING_AUDIT_PROCEDURE.md) 1.3 の方法で一覧にする。パス・SHA256・バージョン情報・署名の状態・由来のパッケージ (ortools・numpy・pandas・protobuf 等) を記録する。
- [x] 各バイナリの構成部品とライセンスを特定する。`ortools.dll` 等に静的リンクされた部品は、ortools v9.15 のタグのソース (CMake の依存定義と wheel のビルド手順) から、wheel のビルドで有効になる部品 (abseil・protobuf・re2・SCIP・HiGHS・COIN-OR・GLPK 等) を確認する。版数が同じことだけでバイナリとソースの対応を確認済みとしない。
- [x] GPLv3 での配布方針 ([DISTRIBUTION_LICENSE.txt](../../../packaging/DISTRIBUTION_LICENSE.txt)) と両立しないおそれのある部品 (例: 第二ライセンスを指定しない EPL-2.0、GPL のみの部品) とライセンス不明の部品を洗い出す。該当があれば、除外・ソースからのビルド等の回避の手段を記録する。
- [x] 各部品の対応ソース (タグ・コミット・アーカイブ) と wheel のビルド条件 (CI の定義・ビルドオプション) を追跡できるかを記録する。追跡できない部品は未解決として残す。
- [x] 新しい依存が同梱する Microsoft 製のランタイム DLL (`msvcp140` 等) を一覧にする。
- [x] 第三者通知に加える項目の下書きを 6.7 に記録する。`packaging/THIRD_PARTY_NOTICES.txt` 等の配布資料は変更しない (SH-Phase 6 で行う)。
- [x] G3 の合否を判定する。

### 5.11 `jpholiday`

- [x] 開発環境と試作 exe C で、外部通信なしに 2026 年 4 月〜2029 年 3 月 (3 年度分) の祝日を生成できることを確認する。PyInstaller で hidden import 等が必要かを記録する。
- [x] 内閣府が公表済みの年 (2026 年・2027 年) の祝日 (振替休日・国民の休日を含む) と照合する。照合に使った公表資料と確認日を記録する。
- [x] 公表前の年 (春分の日・秋分の日等) の扱いを記録し、利用者の祝日編集 (要件定義 S7) で補う前提を確認する。

### 5.12 `openpyxl` の数式無効化

- [x] 試料の文字列セルを作る: 先頭が `=`・`+`・`-`・`@`・タブ・CR の各文字列、DDE 形式 (`=cmd|' /C calc'!A0` 等)、`=HYPERLINK(...)`、`-1+2`、`+81-...` (電話番号の形)。数値の列 (就業時間等) は数値のセルとして作り、処理の対象外であることも確認する。
- [x] `openpyxl` が `=` で始まる文字列を代入時に数式として扱う挙動を確認したうえで、次の方式を比べる。
  - (a) CSV と同じく `'` を前置した文字列とする。
  - (b) 値を変えず、セルの型を文字列 (`data_type = "s"`) に明示する。
  - (c) (b) に引用符プレフィックスのスタイル (`quotePrefix`) を加える。
- [x] 生成した xlsx のシートの XML で、数式 (`<f>`) ではなく文字列として保存されていることを確認する。
- [x] LibreOffice Calc: Ubuntu のランナーで `soffice --headless --convert-to csv` により変換し、各セルが入力した文字列のまま出力され、数式が評価されていないことを自動で確認する。
- [x] Microsoft Excel (利用者が確認): 各方式のファイルを開き、文字列として表示されること、数式の評価や外部連携の警告が出ないこと、セルを編集して確定した後に数式に変わるかを記録する。Excel の版も記録する。
- [x] CSV の規約との一貫性と表示の分かりやすさを踏まえて方式の案を作り、利用者の承認を得る。

### 5.13 結果の判断・要件定義への反映

- [x] 6 章の各節に、合格・部分確認・未確認・不合格と、その根拠を記録する。
- [x] 4.1 の G1〜G4 を判定し、サイズ・初回読込時間の計測値とあわせて利用者に報告する。Go / No-Go を利用者が決める。
- [x] 利用者の承認を得て、確定した内容を要件定義に反映する。
  - 9 章: 依存の版と同梱 DLL の構成、`solver/` の型検査・カバレッジの基準、ワーカー数の上限の初期値。
  - 5.2 節: 2 段階方式の確認結果と制約。
  - 8 章: xlsx の数式無効化の方式。
  - 11 章: SH-Phase 6 への引継ぎ (Sandbox / VM での確認、監査の完了、第三者通知の追加)。
- [x] No-Go の場合は 4.1 のとおり代替案を記録し、要件定義の見直しを利用者と相談する (条件付き Go のため対象外)。

### 5.14 完了処理

- [x] 試作コードが `ruff check`・`ruff format --check` を通り、全品質ゲートが成功し、件数・coverage が 6.0 の基準値から変わらないことを確認する。
- [x] 検証済みの項目だけを完了にし、未確認・不合格の理由を記録する。
- [x] 本書を完了 (凍結) として `docs/shift/implemented/` へ `git mv` し、移動後の本書と要件定義の相対リンクを修正・確認する。
- [x] 日本語の Conventional Commits でコミットし、PR #148 を作成した。PR の最終コミットで必須 CI が成功し、`main` にマージされた時点を SH-Phase 0 の完了とする。マージ後に凍結した本書を更新しない。

## 6. 検証結果

各節は 5 章の作業で記入する。

### 6.0 基準値 (5.1)

判定: **合格**。全品質ゲートが成功し、以後の差分比較に使う基準値を記録した。

| 項目 | 結果 |
| --- | --- |
| 対象コミット | `5bc370c6f7f35f5cdfd6c59caa7df54463eef555` (Windows、Python 3.13.13、2026-12-11) |
| uv sync --locked | 成功 (53 packages を解決、51 packages を確認) |
| ruff check / format | 成功 (`All checks passed!`、`401 files already formatted`) |
| pyright | 成功 (`0 errors, 0 warnings, 0 informations`) |
| pytest (成功 / skip) | 3486 成功 / 1 skip (Windows で利用できない `time.tzset()`、13 分 49 秒) |
| coverage (全体・各ゲート) | 全体 91%、検針 `core/` 96%・`db/` 91%・`public_api/` 93%、業務日誌 `core/` 91%・`db/` 91%・`weather_fetch/` 95%・`pdf_render/` 96%・`mail_compose/` 96%、共通 `paths.py` 95%・`entrypoint.py` 96%・`launcher.py` 100%・`settings.py` 95%・`core/` 94%・`db/` 90%。15/15 ゲート成功 |

### 6.0.1 試作準備 (5.2)

判定: **合格**。試作だけを製品の依存境界から分離し、再現用の入口・試験・CI を
準備した。製品コード・依存ロック・配布設定は変更していない。

| 項目 | 結果 |
| --- | --- |
| 配置・依存境界 | `problem.py`・`scenario.py`・`checker.py` を標準ライブラリ境界に分け、`ortools` の import を `solver_spike.py` だけにした。計測・exe・共存・xlsx の入口も追加した |
| 試料 | 30 人・2027 年 1 月・勤務種類 13 種類の架空標準構成を、固定シード `202701` で生成する |
| 境界試験 | AST の試作内テスト 4 件が成功し、wheel の対象パッケージと `packaging/source-files.txt` に `prototypes/` が含まれないことを確認した |
| 品質 | `ruff check` と `ruff format --check` が成功し、Pylance の構文検査で `problem.py`・`solver_spike.py` にエラーがなかった |
| 実行 smoke | 固定版の依存を `--with` で加え、小規模問題が `OPTIMAL` になり、独立評価器の必須条件検査が通過した。標準構成もローカルの 1 試行で `OPTIMAL`・必須条件検査通過となった |
| xlsx | `baseline` の A2・A3 は `<f>` になり、`prefixed`・`string`・`quote-prefix` は `<f>` を含まず文字列として保存された。後 3 方式のすべてで数値列は数値型のままだった |
| CI | 非必須の Windows / Ubuntu workflow を追加した。依存解決、5 回計測、Windows の onedir exe、Ubuntu の LibreOffice 変換を起動対象にした |

### 6.1 依存の解決と CI (5.3・G1)

| 環境 | `jpholiday`・`openpyxl` import | `ortools` import | 求解状態 | 求解時間 / 全体時間 | 必須条件 |
| --- | ---: | ---: | --- | ---: | --- |
| 開発 PC (Windows、CPython 3.13.13、uv 0.11.32) | 0.563 秒 | 0.698 秒 | `OPTIMAL` | 0.018 秒 / 0.024 秒 | 合格 |
| Windows ランナー | 0.227 秒 | 0.331 秒 | `OPTIMAL` | 0.013 秒 / 0.024 秒 | 合格 |
| Ubuntu ランナー | 0.566 秒 | 1.099 秒 | `OPTIMAL` | 0.008 秒 / 0.010 秒 | 合格 |

- 開発 PCと両ランナーで `uv sync --locked` が成功し、固定版 3 パッケージを `--with` で加えた `exe_entry` で、`jpholiday`・`openpyxl` の import、CP-SAT の最小問題の求解、独立評価器による必須条件の検査がすべて成功した。
- Windows / Ubuntu の確認には workflow run `48774045120` (対象コミット `2a7aa94`) を使った。両 OS の 5.3 ステップは成功した。run 全体は後段の 5.12 の LibreOffice 検査で失敗しているため、G1 と 5.12 の結果は分けて扱う。
- Ubuntu では試作テストの pytest-qt 自動読込に `libEGL.so.1` が必要だったため、試作専用の `pytest.ini` と `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1` を使用する構成へ直した。Qt を使う試作 (5.8・5.9) はこの試作内テストとは別に実行する。
- 一時的な detached worktree で `uv add --no-sync ortools==9.15.6755 jpholiday==1.0.3 openpyxl==3.1.5` と `uv lock` を実行し、53 から 63 パッケージへ 10 件追加して解決した。worktree は削除し、`pyproject.toml`・`uv.lock` の変更はコミットしていない。
- 追加: `absl-py==2.5.1`、`et-xmlfile==2.0.0`、`immutabledict==4.3.1`、`jpholiday==1.0.3`、`numpy==2.5.5`、`openpyxl==3.1.5`、`ortools==9.15.6755`、`pandas==3.1.2`、`protobuf==6.33.6`、`python-dateutil==4.0.0`。
- 既存パッケージの版変更・削除はなかった。特に `tzdata` は `2026.5`、`typing-extensions` は `4.16.0` のまま変わらず、`numpy` は既存ロックになかった新規追加である。
- OR-Tools 9.15.6755 の配布メタデータは `absl-py>=2.0.0`、`numpy>=2.0.2`、`pandas>=2.0.0`、`protobuf>=6.33.1,<6.34`、`typing-extensions>=4.12`、`immutabledict>=3.0.0` を要求する。`jpholiday` に必須の Python 依存はなく、`openpyxl` は `et-xmlfile` を要求する。
- 判定: G1 の全条件を満たしたため、5.3 の範囲は合格とする。

### 6.2 試料・モデル・求解時間 (5.4・5.5・G4)

#### 5.4 の試料・モデル結果

- 試料は `prototypes/sh_phase0/scenario.py` の固定シード `202701` で再現する。対象は 2027 年 1 月 1 日〜31 日、担当者 30 人である。
- 正社員型は 22 人で、公休数固定 14 人・就業時間下限 / 上限 4 人・勤務日数下限 / 上限 4 人である。パート型は常設 4 人・希望日のみ 4 人で、月上限と完全な 7 日間の週上限を持つ。職員 22 は 1 月 10 日からの途中入社である。
- 勤務種類は 13 種類で、宿直は 17:00〜翌 17:00、夜勤は 17:00〜翌 9:00、明休・明残・各休暇・研修・派遣応援を区別した。研修・派遣応援は就業時間に計上するが当現場の必要人員には供給しない。
- 必要人員は毎日 48 区間×一般・資格の 2 系統、計 2,976 件である。平日日中 8 人・休日 / 祝日 5 人、夕方平日 5 人・休日 4 人、夜間 / 早朝 2 人を基準とし、2027-01-15 18:00〜19:00 を 8 人へ上書きした。資格者最低人数は、日中 2 人、それ以外 1 人である。
- 受入応援は 3 枠 (確定 2・未確定 1) で、2027-01-05 08:00〜17:00 2 人、2027-01-12 17:00〜22:00 1 人 (資格指定)、2027-01-20 08:00〜12:00 1 人 (資格指定) である。
- 前月は月途中入社者を除く 29 人×31 日、899 件の架空確定割当を含めた。必須希望 4 件・勤務不可 2 件・休み希望 30 件・勤務種類希望 62 件・回避希望 8 件を持つ。
- 人×日ごとの合計 1、30 分区間の一般 / 資格不足と上限超過、開始日一括 / 暦日按分、月・週の時間、並び、資格勤務、前月持ち越し、新人同士の同時勤務禁止と指導担当同行、希望・選好・2 種類の平準化をモデルへ含めた。
- 目的関数なしで実行可能解を先に求め、その割当をヒントに重み付き目的関数を求める 2 段階の求解器を使った。2 段目が時間内に改善解を返せない場合でも、1 段目の実行可能解を `FEASIBLE` として採用できる。求解上限 10 秒は両段階の合計に適用した。

| 項目 | seed 202701 |
| --- | ---: |
| 担当者×日×勤務種類の割当変数 | 8,723 |
| CP-SAT 全変数 | 18,645 |
| 制約 | 25,088 |
| モデル構築時間 (開発 PC、5.5 の seed 202701) | 4.377 秒 |

- 開発 PC でシード `202701` の求解上限 10 秒・ワーカー 4 の確認が `FEASIBLE` となり、921 件の在籍日割当を得た。5 回計測を含む G4 の判定は 5.5 で行う。
- 独立評価器の必須条件検査が通過し、一般不足・資格不足・上限超過・公出・月間逸脱・希望・作業時間比 / 希望充足率のレンジ・選好の全内訳と目的値が、CP-SAT の評価値と完全一致した。
- 途中の確認で、目的関数なしの実行可能性フェーズでは不足 / 超過変数が「以上 / 以下」制約にとどまると最小値より大きくなれることを検出した。このため `AddMaxEquality(..., [0, 必要 - 供給])` と同じ過剰式へ直し、独立評価との不一致を解消した。
- `calendar_split` の回帰試験も `FEASIBLE`・必須条件合格・評価内訳一致となった。

#### 5.5 の標準構成 (G4)

- 開発 PC は AMD Ryzen 7 5700U、論理 16、CPython 3.13.13、OR-Tools 9.15.6755 で計測した。Windows ランナーは Windows Server 2025 / CPython 3.13.17、Ubuntu ランナーは CPython 3.13.18 である。両ランナーは workflow run `48782363967` (対象コミット `b6960a0`) を使った。
- run 全体は後段の LibreOffice 検査で失敗しているが、Windows / Ubuntu の 5.5 ステップは成功した。保存した 5 回分はそれぞれ `FEASIBLE`、必須条件合格、評価内訳一致であり、5.5 の実測は run 全体の 5.12 の失敗とは分ける。
- 乱数シードは `202701`〜`202705`。求解上限 10 秒は 2 段階の合計であり、モデル構築時間は求解上限に含めず、下表の全体時間には含める。

| 環境 | 状態 (5 回) | 最初の解まで (秒、試行順) | 構築時間 (秒) | 全体時間 (秒、試行順) | 最終評価値 (試行順) | 不足区間 (試行順) |
| --- | --- | --- | ---: | --- | --- | --- |
| 開発 PC | `FEASIBLE`×5 | 6.990 / 2.695 / 4.506 / 5.179 / 5.132 | 4.377〜4.448 | 14.485 / 14.508 / 14.552 / 14.520 / 14.456 | 22,662,800,592 / 43,898,019,736 / 38,244,360,598 / 33,345,681,172 / 32,659,670,522 | 894 / 1,702 / 1,712 / 1,434 / 1,412 |
| Windows ランナー | `FEASIBLE`×5 | 6.372 / 2.182 / 4.118 / 4.466 / 4.499 | 3.833〜4.041 | 13.951 / 14.049 / 14.129 / 13.905 / 14.063 | 22,662,800,592 / 43,608,019,336 / 36,847,358,306 / 31,580,680,472 / 32,561,670,022 | 894 / 1,702 / 1,650 / 1,350 / 1,412 |
| Ubuntu ランナー | `FEASIBLE`×5 | 3.000 / 1.229 / 2.692 / 1.909 / 2.727 | 2.304〜2.387 | 12.339 / 12.399 / 12.400 / 12.418 / 12.421 | 44,412,683,418 / 40,389,020,158 / 34,838,481,322 / 39,219,803,326 / 32,530,853,020 | 1,868 / 1,656 / 1,570 / 1,648 / 1,300 |

開発 PC の最終評価内訳は次のとおりで、CP-SAT と独立評価器が 5 回すべて一致した。

| 指標 | seed 202701〜202705 の順 |
| --- | --- |
| 一般不足 | 1,498 / 2,788 / 2,556 / 2,262 / 2,240 |
| 資格不足 | 248 / 674 / 748 / 508 / 528 |
| 公出割当 | 29 / 14 / 19 / 27 / 29 |
| 月間逸脱 (分) | 46,680 / 79,080 / 36,840 / 45,960 / 38,880 |
| 休み希望 (高) 未達 | 5 / 6 / 5 / 4 / 3 |
| 作業時間比レンジ | 938 / 1,080 / 450 / 650 / 650 |
| 希望充足率レンジ | 1,000 / 500 / 600 / 666 / 666 |
| 休み希望 (中) 未達 | 4 / 5 / 5 / 7 / 6 |
| 休み希望 (低) 未達 | 10 / 12 / 12 / 8 / 8 |
| 勤務希望未達 | 59 / 57 / 53 / 54 / 47 |
| 選好未達 | 397 / 373 / 389 / 393 / 408 |
| 上限超過 | 92 / 36 / 98 / 72 / 322 |

#### 5.5 のワーカー数と変形

| 構成 | 状態 | 最初の解 (中央値、最小〜最大) | 全体時間 (中央値、最小〜最大) | 最終評価値 (中央値、最小〜最大) | 不足区間 (最小〜最大) |
| --- | --- | ---: | ---: | ---: | ---: |
| 標準・1 ワーカー | `FEASIBLE`×5 | 4.449 秒 (3.866〜4.807) | 14.415 秒 (14.374〜14.451) | 30,926,619,392 (24,188,203,492〜40,820,475,044) | 860〜1,830 |
| 標準・4 ワーカー | `FEASIBLE`×5 | 5.132 秒 (2.695〜6.990) | 14.508 秒 (14.456〜14.552) | 33,345,681,172 (22,662,800,592〜43,898,019,736) | 894〜1,712 |
| 標準・8 ワーカー | `FEASIBLE`×5 | 5.221 秒 (2.858〜8.193) | 14.881 秒 (14.834〜14.947) | 37,813,359,204 (22,662,800,592〜43,672,019,736) | 894〜1,720 |
| 暦日按分・4 ワーカー | `FEASIBLE`×5 | 5.643 秒 (4.331〜7.026) | 14.418 秒 (14.200〜14.545) | 37,570,997,332 (23,674,109,874〜47,896,579,952) | 782〜1,890 |
| 30% 固定再生成・4 ワーカー | `FEASIBLE`×5 | 1.964 秒 (1.870〜2.310) | 14.423 秒 (14.299〜14.485) | 27,721,531,826 (19,422,308,092〜35,937,360,018) | 758〜1,478 |
| 供給能力超過・4 ワーカー | `FEASIBLE`×5 | 4.925 秒 (2.894〜6.835) | 14.485 秒 (14.453〜14.630) | 33,865,681,172 (23,182,800,592〜44,237,019,638) | 894〜1,700 |
| 前月未確定・4 ワーカー | `FEASIBLE`×5 | 4.798 秒 (4.218〜5.863) | 11.691 秒 (11.599〜11.710) | 39,230,749,002 (23,331,382,218〜44,039,066,600) | 880〜1,802 |

- 30% 固定再生成は、各 seed の基準案 921 セルから 276 セル (29.97%、表示上 30%) を固定した。固定案の準備時間は 14.231〜14.662 秒で、表の時間は再生成そのものの時間である。
- 供給能力超過試料では、2027-01-15 の 18:00〜19:00 の一般必要人数を 34 人へ設定したため、全試行で不足を残しながらも必須制約を満たす `FEASIBLE` を得た。
- 前月未確定ではモデル構築が 1.599〜1.721 秒へ短縮した。前月 899 件がないため月初境界の拘束が減るが、実運用では未確定前月を通常結果とみなさず、取り扱いを SH-Phase 3 で別途決める。
- 判定: G4 の全条件を満たした。ワーカー数 1・4・8 のいずれも全試行で実行可能解を得たが、8 は 4 より中央値の全体時間・評価値・最初の解の時間を改善しなかった。1 が最小の評価値中央値だったため並列数を増やす効果も試料・乱数シードごとに限定的である。実行環境への過大な負荷を避けつつ調整幅を残せるため、上限は 4 のまま妥当とし、初期値や自動低減は SH-Phase 3 で利用者環境に合わせて再検討する。

### 6.3 2 段階方式 (5.6)

判定: **合格**。3 種類すべてで矛盾を証明し、仕込んだ条件を候補として得た。
候補は確定理由ではなく、UI には「矛盾候補」と表示する。

3 人×2 日の小規模モデルに、公休日数 0 と必須有休、資格勤務と勤務不可、宿直翌日の続きと有休固定の 3 種類の矛盾を仕込んだ。
`prototypes/sh_phase0/infeasibility_spike.py` で各試料を次の 2 粒度で計測した。

- ルール単位: 同じルールの全ての人・日を 1 まとまりにする。
- ルール×人×日単位: ルール・担当者・対象日の組を 1 まとまりにする。月次条件はルール×人、同時勤務条件はルール×日のまとまりにする。

開発 PC (AMD Ryzen 7 5700U、CPython 3.13.13、OR-Tools 9.15.6755) で、時間上限 10 秒、乱数シード 0、1 ワーカー、`cp_model_presolve=True` を使った。

| 矛盾 | 1 段目 | 1 段目求解 (ルール / 人×日) | 2 段目 (ルール / 人×日) | 候補数 (ルール / 人×日) | 候補に含まれた条件 |
| --- | --- | ---: | --- | ---: | --- |
| 公休日数 0 と必須有休 | `INFEASIBLE` | 0.004 秒 / 0.001 秒 | 0.047 秒 / 0.040 秒 | 2 / 2 | `required_holiday_count`・必須勤務 |
| 資格勤務と勤務不可 | `INFEASIBLE` | 0.001 秒 / 0.001 秒 | 0.035 秒 / 0.034 秒 | 2 / 2 | 必須勤務・`unavailable` |
| 宿直翌日の続きと有休固定 | `INFEASIBLE` | 0.003 秒 / 0.002 秒 | 0.034 秒 / 0.038 秒 | 3 / 4 | `resident_followup`・固定割当 (人×日は日別セル条件も含む) |

- 3 例とも 1 段目と 2 段目が 10 秒内に `INFEASIBLE` を証明し、仕込んだ矛盾条件が候補に含まれた。時間内に証明できない `UNKNOWN` は、候補なし・失敗として 1 段目と区別する実装とした。
- 仮定付きモデルは必須条件だけを `only_enforce_if()` でまとめ、仮定リテラルをすべて `add_assumptions()` へ登録した後、`SufficientAssumptionsForInfeasibility()` を呼んだ。目的関数、評価用の不足・超過変数、補助変数の同値定義は仮定対象外である。
- 2 段目は 1 ワーカーでも 4 ワーカーでも 3 例すべて候補を返し、候補は同じだった。製品の初期値は再現性と計測負荷を優先して 1 ワーカーとする。4 ワーカーは禁止しない。前処理は既定どおり有効にし、制限の追加は確認されなかった。
- 小規模試料の仮定数はルール単位 10〜11 件、人×日単位 42 件だった。ルール単位は候補が短くなる一方、複数人・複数日のどの組合せか分からない。人×日単位は候補が 4 件まで増えるが、修正対象のセルへ直接たどれる。
- SH-Phase 3 では初期の利用者表示単位を「ルール×人×日」、対象外の月次条件は「ルール×人」、日全体の資格・指導条件は「ルール×日」とする案とする。候補は確定理由ではないため、UI では「矛盾候補」と表示する。

### 6.4 `solver/` の型検査・カバレッジ (5.7)

判定: **合格**。利用者が strict・行カバレッジ 90% 以上を承認した。

`prototypes/sh_phase0/pyrightconfig.json` で `solver_spike.py` だけを
`typeCheckingMode: strict` にし、次のコマンドを Windows の開発 PC と試作用
workflow の Windows / Ubuntu の双方で実行する構成にした。

```powershell
uv run --with ortools==9.15.6755 pyright -p prototypes\sh_phase0
```

初回の strict 診断は 17 件 (`reportUnknownMemberType` 10 件、
`reportUnknownArgumentType` 7 件) で、すべて OR-Tools 9.15.6755 の型情報に
起因した。内訳は `Constraint.only_enforce_if()` のオーバーロード、
未注釈の `daily_variables` から広がる `Unknown`、protobuf の
`CpModelProto.variables` / `constraints` の要素型不明だった。

初回診断を消すために、`only_enforce_if()` とモデルの件数取得をそれぞれ
1 つの小さな関数へ分離し、OR-Tools 境界の 3 行だけに
`# pyright: ignore[...]` を置いた。`daily_variables` は明示的な
`list[cp_model.IntVar]` とした。業務ロジックや `solver_spike.py` 全体を
緩和する設定は使わず、最終診断は 0 errors / 0 warnings / 0 informations。
抑止は 2 ラッパー・3 コメント行であり、ファイル全体またはルール全体の
`reportUnknown*` 無効化はしていない。

`test_solver_quality_spike.py` に 3 人×7 日の小規模試験を追加した。試料シード
`202701`、求解シード `17`、単一ワーカー、2 秒上限で同じ問題を 2 回解き、
割当が一致すること、独立評価器の必須条件と評価内訳が一致することを確認する。
専用テストだけを次のコマンドで計測した結果は、`solver_spike.py` 480
statement のうち 194 行未到達、行カバレッジ 60% だった。

```powershell
uv run --with ortools==9.15.6755 pytest `
  -c prototypes\sh_phase0\pytest.ini `
  prototypes\sh_phase0\tests\test_solver_quality_spike.py `
  --cov=prototypes.sh_phase0.solver_spike --cov-report=term-missing
```

60% は小規模試験 1 件だけの計測であり、製品で採用する目標値ではない。
SH-Phase 3 の製品 `solver/` では、全 solver テストを合算した行カバレッジを
90% 以上とする案とした。単一ワーカー固定シードの通常求解・独立評価器との
照合に加え、到達しにくい分岐は次の方法で製品テストを作る。

- 時間切れ・`UNKNOWN`: 小さい決定的な時間上限、または CpSolver 境界の
  制御可能なフェイクで状態・未解時の戻り値を検証する。実 OR-Tools の
  `UNKNOWN` を再現する試験と境界後処理の単体試験を分ける。
- 中断: `StopSearch()` と最良解取得を実 UI とは分け、ワーカースレッドから
  制御する小規模統合試験と、コールバック通知を Qt シグナルへ渡す試験を
  SH-Phase 3 で追加する。実スレッド・イベントループの確認は 5.8 で行う。
- `INFEASIBLE`: 5.6 の 3 種類の固定矛盾試料に、通常求解経路からも
  解なし・評価値なしを返す回帰試験を加える。CpSolver の状態分岐については
  フェイクを使い、実ネイティブの不安定な再現に依存しない。

利用者は 2026-12-11 に、`solver/` を strict とし、製品の全 solver テストで
行カバレッジ 90% 以上を CI ゲートとする基準を承認した。`# pyright: ignore`
は OR-Tools の型境界へ限定し、用途と診断コードを明示する。試作段階では
60% の計測値を成果として残すだけで、まだこの 90% ゲートを適用しない。
確定した 2 点を 5.13 で要件定義 9 章へ反映した。

### 6.5 追加検証 (5.8)

判定: **合格**。別スレッド・中断・決定性・外部通信なし・差分最小化・
PySide6 / WeasyPrint との共存を確認した。DLL は読込順で再利用パスが変わるため、
両順を SH-Phase 3 以降も品質ゲートに残す。

- `additional_spike.py` に、5.8 の計測を 1 コマンドで再現できる入口を追加し、
  Windows / Ubuntu の試作用 workflow へ組み込んだ。開発 PC では Python 3.13.13、
  OR-Tools 9.15.6755、PySide6 6.12.0 を使って次を確認した。
- 別スレッド: `QApplication` のイベントループを動かし、`QThread` 内で標準構成を
  2 段階求解した。開始 6.628 秒で 22,662,800,592 点・921 セルの途中案を
  `Signal` でメインスレッドへ渡し、10 秒後に `StopSearch()` を呼ぶと 0.080 秒で
  中断した。中断案は独立評価器の必須条件・評価内訳に合格した。
  10ms タイマーは 1,450 回動作し、遅れは最大 24.620ms、平均間隔 9.995ms
  だった。評価値が Qt の 32-bit `Signal(int)` 上限を超えて `OverflowError`
  になることを実測したため、試作では `Signal(object)` にした。
- 決定性: ワーカー数 1、乱数シード 202701、決定的な時間上限 10、実時間上限
  20 秒で 5 回求解した。開発 PC の再計測で 5 回すべて `OPTIMAL`、割当 SHA-256
  `c0e66a70010df38ed381100f6e83c4fd65a67e8d10886de39bef603ec827a9e7`、
  評価値 24,188,203,492 で一致し、独立評価も全試行合格だった。求解時間は
  5.371〜5.614 秒、モデル構築を含む全体時間は 10.324〜10.390 秒だった。
  単独コマンドでも環境内の状態・割当・独立評価に不一致があれば終了コード
  1 とするようにした。Windows / Ubuntu の matrix job が保存する各
  `additional.json` を後続 job が `determinism_compare.py` で比較し、
  `same_assignment_across_environments`・各環境の状態・割当 SHA-256 を成果物
  へ保存する。5.8 以外の追加検証が失敗しても両ランナーの成果物があれば比較
  ジョブは実行し、OS 間の一致は CI の失敗条件にしない。
  Run `48837446743` で Windows 5 回の求解時間は 4.977〜5.037 秒、全体時間は
  9.809〜9.875 秒、Ubuntu 5 回は求解時間 2.494〜2.617 秒、全体時間
  4.720〜4.874 秒だった。両ランナーとも 5 回すべて `OPTIMAL`・独立評価合格で、
  割当 SHA-256 は開発 PC と同じ
  `c0e66a70010df38ed381100f6e83c4fd65a67e8d10886de39bef603ec827a9e7` だった。
  Windows / Ubuntu / 開発 PC の OS 間でも割当と状態は一致した。workflow
  全体は後続の 5.12 で CR / LF の不一致が原因として失敗したが、5.8 の
  両ランナー計測と artifact 取得、同じ比較スクリプトによる確認は完了した。
- 外部通信: 実行可能解を得る 10 秒の求解中、`sys.addaudithook` で
  `socket.*` / `urllib.*` を監視し 0 件だった。Windows の
  `Get-NetTCPConnection` と `Get-NetUDPEndpoint` も 7 回を計測し、当プロセスの
  TCP / UDP endpoint は 0 件だった。ネイティブ DLL の外部通信については
  Python のフックだけでは検出できないため、Windows の OS レベル確認を併記する。
- 差分の最小化: 基準案 (評価 22,662,800,592) に希望 3 件の変更と
  `職員01` の 2027-01-06 欠勤を加えた。求解上限は 20 秒とした。

  | 方式 | 状態 | 変更セル | 業務評価値 | 最初の解 / 全体時間 | 必須条件 |
  | --- | --- | ---: | ---: | ---: | --- |
  | ヒントなし | `OPTIMAL` | 642 | 23,875,328,620 | 5.673 秒 / 10.015 秒 | 合格 |
  | 影響セルを除く部分ヒント | `FEASIBLE` | 237 | 31,469,062,512 | 3.342 秒 / 7.928 秒 | 合格 |
  | 全基準案ヒント + 変更 1 セル 10 億点 | `FEASIBLE` | 2 | 22,838,800,588 | 6.508 秒 / 24.651 秒 | 合格 |

  変更罰則を含む求解評価値は 25,838,800,588 だった。部分ヒントだけでは 237
  セルを変更し、強い変更罰則を加えると 2 セルまで減った。変更罰則は業務
  評価と別の最適化目的として記録し、最終案の業務評価は独立評価器で再計算する。
- 共存: import キャッシュを避けるため、開発環境では各読込順を独立プロセスで
  `qt,weasyprint,solver` と `solver,weasyprint,qt` の順に実行し、どちらも小規模
  求解 `OPTIMAL`・必須条件合格・PDF 4,492 bytes となった。両順で OR-Tools の
  `ortools.dll`・`libprotobuf.dll`・`libscip.dll`・`highs.dll` と WeasyPrint の
  MSYS2 UCRT64 `libpango-1.0-0.dll`、QtCharts の `Qt6Charts.dll` を同じプロセス
  へ読み込んだ。基準順では uv キャッシュ配下の
  `ortools/.libs/zlib1.dll` と `C:\msys64\mingw64\bin\zlib1.dll` の両方、逆順では
  `ortools/.libs/zlib1.dll` のみが実際に読み込まれた。
  同名 DLL の再利用によりパス構成は変わったが、双方で求解と PDF 生成が成功した。
  C 構成の試作 exe でも独立プロセスの基準順・逆順を実行した。基準順では
  `_internal\zlib1.dll` と `_internal\ortools\.libs\zlib1.dll`、逆順では
  `_internal\ortools\.libs\zlib1.dll` のみが実際に読み込まれた。Pango の
  `_internal\libpango-1.0-0.dll` と OR-Tools / QtCharts の DLL は双方に残り、
  求解・PDF 生成ともに成功した。Windows の同名 DLL の先着再利用を前提に、
  両順を品質ゲートとして残す。

### 6.6 PyInstaller・サイズ・初回読込時間 (5.9・G2)

| 構成 | 展開後のサイズ | インストーラーのサイズ | A との差 (展開後 / インストーラー) |
| --- | --- | --- | --- |
| A (基準) | 123.92 MiB | 37.68 MiB | - |
| B (+ ortools) | 276.80 MiB | 73.35 MiB | +152.88 MiB / +35.66 MiB |
| C (+ jpholiday・openpyxl) | 278.18 MiB | 74.00 MiB | +154.27 MiB / +36.32 MiB |

| 環境 | import 完了 (1 回目 / 2〜5 回目) | 最初の求解完了 (1 回目 / 2〜5 回目) |
| --- | --- | --- |
| Windows ランナー | B 1.322 秒 / 1.231 秒平均、C 1.572 秒 / 1.331 秒平均 | B 12.156 秒 / 11.774 秒平均、C 13.348 秒 / 13.031 秒平均 |
| ランナー成果物を再実行した開発 PC | B 1.877 秒 / 1.610 秒平均、C 1.979 秒 / 1.510 秒平均 | B 14.211 秒 / 14.198 秒平均、C 14.254 秒 / 13.634 秒平均 |

- 判定: 合格。Windows ランナー (Python 3.13.17・Windows Server 2025) で製品と
  同じ onedir・UPX なしの A/B/C を PyInstaller 6.22.3・
  `pyinstaller-hooks-contrib` 2026.9 でビルドし、Inno Setup 6.7.3 の
  `lzma2`・`SolidCompression=yes` で 3 種類のインストーラーを作成した。
  workflow run `48824087967` は他の試作項目の job で失敗したが、独立した
  `5.9 Windows A/B/C 試作` job は成功し、ランナーの `report.json` を含む成果物を
  保存した。G2 の機能条件は、サイズ・時間の数値基準を設けない P4 と合わせて
  合格とする。
- A/B/C の入口は PySide6 (QtWidgets・QtCharts) と WeasyPrint を先に読み、
  B/C では PATH を System32 と Windows ディレクトリだけに絞って、標準構成を
  ワーカー 4・10 秒上限で求解した。C の 2 回目は OR-Tools を先に読む順も
  実行した。ランナーとランナー成果物を開発 PC で再実行した各 5 回すべてで B/C は
  `FEASIBLE`、必須条件と評価内訳が独立評価に合格し、C は `jpholiday` の
  2027 年祝日 17 件と 4 KB 超の xlsx 生成も成功した。
- 入口の動的 import に対して試作内の
  `checker`・`scenario`・`solver_spike` を hidden import へ追加した。
  OR-Tools は hooks-contrib のフックに加え `collect_all("ortools")` を使い、
  DLL は `ortools/.libs/` の配置を維持する必要があった。`jpholiday` と
  `openpyxl` も C では `collect_all` を使った。
- PE の import table では `ortools.dll` が `abseil_dll.dll`・`bz2.dll`・
  `highs.dll`・`libprotobuf.dll`・`libscip.dll`・`re2.dll`・`zlib1.dll`
 へ直接依存し、`cp_model_helper.pyd` も `ortools.dll`・protobuf を参照していた。
  これらは除外しなかった。一方、hook と `collect_all` の両方で `_internal/`
  直下へ重複していた 7 DLL は解析結果から `ortools/.libs/` 側と同一のため、
  ルート側だけを除外して 5 回の B/C を再実行し、求解・PDF・共存が成功した。
- B の抽出済みディレクトリ内訳は OR-Tools 79.66 MiB、NumPy 本体 6.07 MiB
  と `.libs` 20.18 MiB、pandas 本体 12.74 MiB と `.libs` 0.55 MiB、
  protobuf 0.69 MiB、pybind11-abseil 0.24 MiBだった。これら以外は
  `_internal` 直下や Python archive に入る。C の B との差は主に openpyxl
  0.80 MiB と jpholiday 0.04 MiBで、総展開差は 1.38 MiBだった。
- C の実行中、Pango は `_internal\libpango-1.0-0.dll`、基準側の zlib は
  `_internal\zlib1.dll`、OR-Tools 側は `_internal\ortools\.libs\zlib1.dll`
  と `ortools.dll`・`libscip.dll`・`highs.dll`・`libprotobuf.dll` を
  実際に読み込んだ。読込順を逆にしても求解と PDF 生成に成功し、Windows の
  同名 DLL の取り違えは今回の実測では発生しなかった。
- 成果物を Actions artifact へ保存した当初、`.` で始まる
  `ortools/.libs` が除外され、ダウンロードした B/C だけ `cp_model_helper` の
  DLL 読込に失敗した。artifact に `include-hidden-files: true` を設定して
  `ortools.dll`・`libscip.dll`・`highs.dll`・`zlib1.dll` 等 9 DLL を含めた
  成果物へ修正し、開発 PC へ再ダウンロードして同じ 5 回計測に成功した。
- Microsoft Defender を含む保護機能の影響はスキャン単独で分離していない。
  ランナーでは 1 回目から 2〜5 回目平均までの増加が import で B 0.091 秒・
  C 0.241 秒、最初の解までで B 0.382 秒・C 0.317 秒だった。開発 PC の
  同一成果物では import で B 0.267 秒・C 0.469 秒、最初の解までで
  B 0.012 秒・C 0.620 秒だった。これらはスキャンと OS のファイルキャッシュ、
  求解負荷を分離していない合計の差として扱う。

### 6.7 ライセンス・対応ソース (5.10・G3)

- 判定: **条件付き合格**。ただし、PyPI の
  `ortools-9.15.6755-cp313-cp313-win_amd64.whl` をそのまま再配布する案は
  GPLv3 の配布方針に適合しないため、**不合格**とする。`USE_COINOR=OFF` で
  OR-Tools v9.15 を自前ビルドし、実バイナリへ COIN-OR が入っていないことと
  再ビルド記録を SH-Phase 6 で監査することを採用条件とする。
- 監査対象は workflow run `48824087967` の成果物
  `sh-phase0-pyinstaller-windows`、コミット
  `833dec49d679c9726fca70bc5eab29ac7ef76a89` とした。A と C を比較した
  ネイティブ差分は 95 件追加・0 件変更だった。パス、SHA256、ファイル版、
  署名状態・署名者、パッケージ帰属の全件は
  [licensing_audit_report.json](../../../prototypes/sh_phase0/licensing_audit_report.json)
  に残した。[licensing_audit_spike.py](../../../prototypes/sh_phase0/licensing_audit_spike.py)
  が再採取し、5.9 の workflow でも自動生成する。
- 95 件の内訳は OR-Tools とその DLL・拡張 28 件、NumPy と OpenBLAS 15 件、
  pandas 45 件、protobuf 1 件、Pillow 1 件、Python / SQLite 3 件、
  Microsoft Visual C++ runtime 2 件だった。未知の帰属は 0 件。90 件は署名なし、
  5 件は署名有効だった。署名有効は Python Software Foundation 署名の
  `_sqlite3.pyd`・`_zoneinfo.pyd`・`sqlite3.dll` と、Microsoft 署名の
  `msvcp140` 2 件である。署名がないこと自体は違法・改変を示さない。

  | 主要ファイル | SHA256 | 版情報 | 署名 |
  | --- | --- | --- | --- |
  | `ortools/.libs/ortools.dll` | `509bd135d9774419447838d4b9cfe72073343a4145db3ddec850dfdcd7f9c819` | なし | なし |
  | `ortools/.libs/libscip.dll` | `d585cfb0af05b189e6c3cb3b4b3c7e78199e3d75a1186a517a744e3bf06a57bd` | なし | なし |
  | `ortools/.libs/highs.dll` | `d1e8df4e73f115176afd3f0d764251d2b77e7c237696db57a461b9af41dd6975` | 1.12.0 / HIGHS | なし |
  | `ortools/.libs/libprotobuf.dll` | `58cb1e5ba158d5cb00169d72f5925627dbfa0898006ad40af17a7267ff8b01ab` | 33.1.0 / Google | なし |
  | `numpy.libs/libscipy_openblas64_*.dll` | `4e39871015dc1470c682dc512497ee22cc0dd189fc35aac1d6767605843f2a7a` | なし | なし |
  | `numpy.libs/msvcp140-*.dll` | `a4c2229bdc2a2a630acdc095b4d86008e5c3e3bc7773174354f3da4f5beb9cde` | 14.40.33810.0 / Microsoft | 有効 |
  | `pandas.libs/msvcp140-*.dll` | 同上 | 14.40.33810.0 / Microsoft | 有効 |

- OR-Tools `v9.15` のタグはコミット
  `551ad10d94835c99e5e1e684500d3db398c0e345` で、wheel に版名
  `9.15.6755` として収録されている。Windows の Python 用 workflow は VS2022、
  Release、`BUILD_PYTHON=ON`、`BUILD_DEPS=ON` を使う。`USE_COINOR`、
  `USE_HIGHS`、`USE_SCIP` は既定 ON、`USE_GLPK` は既定 OFF である。
  - CMake は Windows では `ortools` を共有 DLL、COIN-OR ライブラリを静的
    ライブラリにし、`cbc_interface.cc`・`clp_interface.cc` をまとめる
    `ortools.dll` へ Cbc/Clp、Osi、Cgl、CoinUtils をリンクする。
  - PE import table には HiGHS、SCIP、abseil、protobuf、RE2、bzip2、zlib が
    別 DLL として現れた。Windows では Coin 系の DLL が別にコピーされず、
    import table にも現れないため、CMake 上の静的リンク対象であることが
    監査根拠になる。
  - 固定した参照は Abseil `20250814.1`、protobuf `v33.1`、RE2
    `2025-08-12`、zlib `v1.3.1`、HiGHS `v1.12.0`、SCIP `v10.0.0`、
    SoPlex `v8.0.0`、Eigen `3.4.0`、CoinUtils `cmake/2.11.12`、Osi
    `cmake/0.108.11`、Clp `cmake/1.17.10`、Cgl `cmake/0.60.9`、Cbc
    `cmake/2.10.12`、pybind11 `v2.13.6`、pybind11-abseil `v202402.0`。
  - bzip2 の `GIT_TAG` は `master` で、タグ `v9.15` だけでは正確なコミットを
    特定できない。wheel の `.dist-info` にあるライセンスは
    OR-Tools 本体の `LICENSE` だけで、同梱 DLL の通知、SBOM、ビルド
    アテステーション、使用した依存コミット一覧は含まれない。したがって
    公開 wheel と上流タグの版一致は、実バイナリとソースの対応の証明にはならない。
- GPLv3 との不適合リスク:
  - 固定タグの CoinUtils・Osi・Clp・Cgl・Cbc の LICENSE はすべて
    **EPL-1.0** で、GPLv3 に対する第二ライセンス指定がない。既定構成では
    これらを `ortools.dll` に静的リンクするため、公開 wheel を Qt Charts
    を含む GPLv3 アプリへ組み合わせる案は不合格とする。
  - GLPK は既定で OFF で、今回の wheel に含まれる根拠はなかった。
  - OR-Tools、Abseil は Apache-2.0、protobuf・RE2 は BSD-3-Clause、HiGHS
    は MIT、SCIP・SoPlex は Apache-2.0、Eigen は
    `EIGEN_MPL2_ONLY` により MPL-2.0、zlib は Zlib、bzip2 は
    bzip2 License である。
  - 回避策は、固定タグと固定した依存コミットから OR-Tools を
    `-DUSE_COINOR=OFF` でビルドする。CP-SAT だけを使う製品構成では
    `-DUSE_HIGHS=OFF -DUSE_SCIP=OFF -DBUILD_MATH_OPT=OFF -DBUILD_FLATZINC=OFF`
    も適用候補とし、不要なコンポーネントを減らしてから Python wheel と
    PyInstaller を再生成する。SH-Phase 6 では、ビルドオプション、完全な
    依存コミット、パッチ、コンパイラー、PE 依存、再現ビルド、Coin 系シンボルの
    不在を検証し、確認前は配布しない。
- Python・wheel の部品も次の状態で記録した。

  | 部品 | ライセンス | 対応ソースの状態 |
  | --- | --- | --- |
  | OR-Tools 9.15.6755 | Apache-2.0 | 上流タグは追跡可能。公開 wheel のビルドログ・完全な依存固定は未立証 |
  | NumPy 2.5.5 | BSD-3-Clause 等、OpenBLAS を含む | NumPy タグ候補はあるが、同梱 OpenBLAS の実版・対応ソース・wheel のビルド条件は未立証 |
  | pandas 3.1.2 | BSD-3-Clause | タグ候補はあるが、45 個の拡張モジュールと公開 wheel のビルド対応は未立証 |
  | protobuf 6.33.6 | BSD-3-Clause | Python `_upb` 拡張と公開 wheel のビルド対応は未立証 |
  | absl-py 2.5.1 / immutabledict 4.3.1 | Apache-2.0 / MIT | 純 Python。PyPI 配布タグの取得・SHA256 は SH-Phase 6 で固定する |
  | `jpholiday` 1.0.3 | MIT | 純 Python |
  | `openpyxl` 3.1.5 / et-xmlfile 2.0.0 | MIT | 純 Python |
  | Python 3.13.17 / SQLite 3.50.4 | PSF / Public Domain | C との差分に現れるが既存 python-build-standalone の監査項目。実ビルド対応は BM-Phase 7 の未解決事項を継続する |
  | Pillow 13.0.0 | MIT-CMU と同梱ライブラリの各ライセンス | `_imagingft.pyd` は今回の組合せ差分。既存の Pillow 対応ソース・通知監査に含める |

- 新しい依存が持ち込んだ Microsoft runtime は、`numpy.libs` と `pandas.libs`
  に同一 SHA256 の `msvcp140-a4c2229bdc2a2a630acdc095b4d86008.dll` が各 1
  件ある。双方とも `14.40.33810.0`、Microsoft Corporation、署名状態は
  Valid であった。これとは別に `_internal/MSVCP140.dll`、`VCRUNTIME140.dll`、
  `VCRUNTIME140_1.dll`、UCRT API-set DLL が A にも存在する。署名だけで
  再配布可とはせず、Visual Studio 2022 の REDIST 一覧・ライセンス条項と
  wheel に含める必要を SH-Phase 6 で確認する。
- 第三者通知案 (SH-Phase 6 で `packaging/THIRD_PARTY_NOTICES.txt` へ反映):
  OR-Tools、Abseil、protobuf、RE2、SCIP、SoPlex、HiGHS、Eigen、zlib、bzip2、
  pybind11、pybind11-abseil、NumPy、OpenBLAS、pandas、protobuf Python、
  absl-py、immutabledict、jpholiday、openpyxl、et-xmlfile、Python/SQLite、
  Pillow、Microsoft Visual C++ runtime。自前ビルドで Coin-OR を除外した場合、
  除外した版・オプション・バイナリ確認方法も対応ソース資料へ残す。

### 6.8 `jpholiday` (5.11)

- 判定: **合格**。
- `jpholiday==1.0.3` の純 Python 実装を
  [holiday_spike.py](../../../prototypes/sh_phase0/holiday_spike.py)
  で検証した。対象は 2026-04-01〜2029-03-31 の 3 年度分で、対象期間
  52 件 (2026 年 13 件、2027 年 17 件、2028 年 16 件、2029 年 6 件) を
  生成した。各年の件数は同じ対象期間内の件数であり、2026・2027 年の公表値
  照合には期間外の 1〜3 月も含む年間 18 件・17 件を使った。
- Python の監査フックで DNS、bind、接続、送信の監査イベントを拒否し、
  通信試行があれば失敗とした。開発環境と 2026-12-12 に新規ビルドした
  onedir / UPX なしの試作 exe C の両方で、`frozen`、52 件、期間別件数、
  公表年照合、ネットワーク試行 0 件が確認できた。exe C は PATH を
  `System32` と Windows ディレクトリだけへ絞って起動し、祝日照合を行うまで
  の結果 JSON を残した。生成物は `prototypes/sh_phase0/out/` の
  ignore 対象で、Git / Release には含めない。
- PyInstaller C では、`exe_entry.py` が `holiday_spike.py` を静的 import
  するため、試作モジュール自体の hidden import は不要だった。`jpholiday`
  は `holiday_spike.py` から動的 import するため、既存の
  `collect_all("jpholiday")` が必要である。これだけを外した臨時ビルドは
  `ModuleNotFoundError: No module named 'jpholiday'` で失敗した。
  `collect_all` により純 Python の `jpholiday` パッケージとサブモジュール、
  型情報が収集され、ネイティブ DLL の追加はなかった。`openpyxl` と同じ
  C の `collect_all` で扱えた。

  | 内閣府公表年 | 公表件数 | 生成件数 | 日付差異 | 名称差異 | 判定 |
  | --- | ---: | ---: | ---: | ---: | --- |
  | 2026 | 18 | 18 | 0 | 0 | 合格 |
  | 2027 | 17 | 17 | 0 | 0 | 合格 |

- 照合した公表資料は内閣府「国民の祝日について」
  https://www8.cao.go.jp/chosei/shukujitsu/gaiyou.html
  で、確認日は 2026-12-12。振替休日は jpholiday の
  「元の祝日 振替休日」という名称を内閣府表の休日へ正規化し、
  公表済みの 2026-05-06・2027-03-22 を振替休日として照合した。
  未公表の 2029-02-12 も同じ名称規則の参考値として生成した。
  2026-09-22 は「国民の休日」と照合した。
- 内閣府ページが 2028・2029 年を公表していない時点では、これらの年は
  `provisional` として表示し、ライブラリ算出値を参考値とする。春分の日・
  秋分の日は国立天文台が原則として前年 2 月に翌年分を官報公表するため、
  確定値は公表後に利用者が確認する。製品では利用者の祝日編集 (要件定義
  S7) により追加・削除・日付変更できる前提を維持し、未公表年を確定値として
  自動ロックしない。
- 再実行コマンドと出力契約は
  [README.md](../../../prototypes/sh_phase0/README.md) に記載した。
  [試作 workflow](../../../.github/workflows/sh-phase0-spike.yml) の
  Windows / Ubuntu matrix で同じ照合を自動実行し、exe C の結果へも同じ
  レポートを含める。

### 6.9 `openpyxl` の数式無効化 (5.12)

判定: **合格**。方式 (c) を利用者が承認し、Excel と LibreOffice の双方で
数式化されないことを確認した。

- 4 種類の試作を生成し、シート XML・openpyxl での再読込・数値列を検査した。
  `baseline` では DDE と `HYPERLINK` の A2・A3 が数式 (`<f>`) になり、
  文字列型 (`data_type = "s"`) に明示した安全側 3 方式では式要素がなかった。
- (a) `prefixed` は全セルの実値の先頭に `'` が入り、表示値を変える。
  (b) `string` は実値を維持して数式解釈を止めるが、引用符プレフィックスの
  スタイルは付かない。 (c) `quote-prefix` は (b) に加えて、全対象セルへ
  `quotePrefix` を付けて実値を維持する。3 方式とも数値列の値と数値型を維持した。
- Ubuntu 26.04 の LibreOffice 26.2.7.3 で安全側 3 方式を CSV へ変換した結果、
  すべて DDE・`HYPERLINK`・各先頭記号・タブを変えず出力し、数式として評価
  されなかった。先頭 CR だけはスプレッドシートの表示上の改行として LF へ
  正規化された。改行コード以外の差分を数式評価または値の変更として失敗に
  する自動検査へ修正した。
- 試作 workflow は 3 方式すべてを Ubuntu で LibreOffice へ CSV 変換して検査する。
  修正後の GitHub Actions 実行
  ([run 48858384200](https://github.com/sho-kawasaki-dd/meter-reading-app-mini/actions/runs/48858384200))
  は Ubuntu ジョブが成功し、成果物の 3 CSV も `matches_input = true` を確認した。
  `prefixed` は入力値へ加えた引用符を含めて維持し、`string`・`quote-prefix`
  は入力した実値を維持した。
- Microsoft Excel 365 バージョン 2611 (ビルド 20625.20174 クイック実行) で、
  方式 (a)・(b)・(c) はすべて文字列として表示され、数式評価や外部連携の
  警告はなかった。先頭タブ・先頭 CR の空白は表示上は視認できなかった。
  (a) は引用符を消去すると、(b) は編集モードへ入り Enter だけでも、
  数式化された。(c) は通常の表示では文字列のままで、引用符を消去すると
  数式化された。
- 利用者が方式 (c) (`data_type = "s"` と `quotePrefix`) を承認した。方式 (a)
  は実値を変え、方式 (b) は編集して確定した後に文字列を維持しないため、
  (c) を採用案とする。

### 6.10 Go / No-Go の判定 (5.13)

| # | 判定 | 根拠 |
| --- | --- | --- |
| G1 | 合格 (5.3) | 開発 PC・Windows / Ubuntu ランナーで固定版 3 パッケージの import・CP-SAT 求解・独立評価が成功。一時的 worktree で `uv lock` も成功し、既存版の変更なく 10 パッケージを追加できた |
| G2 | 合格 (5.9) | Windows ランナーで A/B/C の onedir・UPX なしのビルドとインストーラー作成、PATH を絞った B/C の標準求解、必須条件・評価内訳・DLL 共存を 5 回ずつ確認。ランナー成果物を開発 PC へ展開して 5 回再計測し、サイズ・読込時間・解の取得時間を記録 |
| G3 | 条件付き合格 (5.10) | 95 件を実ファイルから棚卸し。公開 OR-Tools wheel の COIN-OR (EPL-1.0) 静的リンクは GPLv3 方針に適合しないため、そのまま採用しない。`USE_COINOR=OFF` での自前ビルド、依存コミット固定、再生成バイナリ監査を SH-Phase 6 の必須条件とした |
| G4 | 合格 (5.5) | 開発 PC・Windows ランナー・Ubuntu ランナーで標準構成 5 回すべてが 10 秒以内に `FEASIBLE`、必須条件合格・評価内訳一致。ワーカー上限の初期値 4 も変形計測で妥当 |
| 利用者の判断 | **条件付き Go** (2026-12-12) | G1〜G4 の確認根拠を承認。公開 wheel は配布しない。SH-Phase 6 で `USE_COINOR=OFF` の自前ビルドと実バイナリの再現監査を完了できることを、OR-Tools を含む配布の採用条件とする |

サイズと初回読込時間には数値基準を設けない P4 に基づき、利用者へ次を報告した。

| 項目 | A (基準) | B (+ OR-Tools) | C (3 依存) |
| --- | ---: | ---: | ---: |
| 展開後 | 123.92 MiB | 276.80 MiB | 278.18 MiB |
| インストーラー | 37.68 MiB | 73.35 MiB | 74.00 MiB |
| OR-Tools 系の展開増分 | - | +152.88 MiB | +154.27 MiB |
| インストーラー増分 | - | +35.66 MiB | +36.32 MiB |

- Windows ランナーでは C の CP-SAT import 完了が 1 回目 1.572 秒、
  2〜5 回目平均 1.331 秒、最初の求解完了が 1 回目 13.348 秒、
  2〜5 回目平均 13.031 秒だった。
- 開発 PC で同じ成果物を再実行した場合、C の import 完了は 1 回目
  1.979 秒・2〜5 回目平均 1.510 秒、最初の求解完了は 1 回目 14.254 秒・
  2〜5 回目平均 13.634 秒だった。
- 求解時間の 10 秒は 2 段階の合計であり、モデル構築とスキャナー・OS
  キャッシュの影響を含む読込時間とは分けて評価する。

### 6.11 完了処理 (5.14)

判定: **合格**。技術検証に必要な品質ゲートを再実行し、製品テストの件数・skip
と coverage の各基準値は 6.0 から変化しなかった。

| 項目 | 5.14 の結果 | 6.0 との差 |
| --- | --- | --- |
| 対象コミット | `481765c` (Windows、Python 3.13.13、2026-12-12) | 製品コード・依存ロック変更なし |
| `uv sync --locked` | 成功 (53 packages を解決、51 packages を確認) | 変化なし |
| `ruff check` | 成功 (`All checks passed!`) | 変化なし |
| `ruff format --check` | 成功 (`427 files already formatted`) | 6.0 の 401 件から 26 件増加。試作の Python ファイルと spec をリポジトリ全体の Ruff 対象へ追加した分で、失敗・整形差分なし |
| `pyright` | 成功 (`0 errors, 0 warnings, 0 informations`) | 変化なし |
| `pytest --cov` | 3486 成功 / 1 skip、13 分 59 秒、全体 91% | 成功・skip 件数と coverage は変化なし。時間は計測環境の負荷を含むため基準値の同一性の対象外 |
| coverage の各ゲート | 全体 91%、検針 `core/` 96%・`db/` 91%・`public_api/` 93%、業務日誌 `core/` 91%・`db/` 91%・`weather_fetch/` 95%・`pdf_render/` 96%・`mail_compose/` 96%、共通 `paths.py` 95%・`entrypoint.py` 96%・`launcher.py` 100%・`settings.py` 95%・`core/` 94%・`db/` 90%。15/15 成功 | 変化なし |

- 未確認・不合格として新たに完了扱いへ含める項目はない。6.7 の公開 wheel は
  GPLv3 方針との組合せでは不合格と判定し、`USE_COINOR=OFF` の自前ビルドと
  実バイナリ監査を SH-Phase 6 へ明示的に引き継いだうえで、G3 を条件付き合格、
  全体を条件付き Go とした。
- 本書を `docs/shift/implemented/` へ移動した。移動後の参照先を修正し、
  要件定義 11 章も `implemented/` 配下を参照するように更新した。
- PR [#148](https://github.com/sho-kawasaki-dd/meter-reading-app-mini/pull/148)
  を日本語の Conventional Commits で作成し、凍結前コミットで Windows / Ubuntu
  の必須 CI 成功を確認した。最終コミットでも必須 CI の成功を条件に `main`
  へマージする。マージ完了後は、凍結した本書を更新しない。

## 7. リスク・留意点

- DLL の同名衝突: ortools の `zlib1.dll` と製品の MSYS2 由来の `zlib1.dll` が同じ名前である。Windows は読込済みの同名 DLL を再利用することがあり、版の違いで異常終了や誤動作が起こりうる。5.8・5.9 で実際に読み込まれる DLL を確認する。
- サイズ: ortools は pandas・numpy・protobuf を必須とし、`cp_model` の import で pandas も読み込まれるため、pandas を除外できない見込みである。インストーラーの増加は計測して利用者が判断する (P4)。
- ライセンス: 5.10 で、公開 wheel の `ortools.dll` に
  EPL-1.0 の Coin-OR 部品が静的リンクされることを確認した。現行 wheel を
  GPLv3 の配布へ使えず、`USE_COINOR=OFF` の自前ビルドと実バイナリ監査が
  SH-Phase 6 の必須条件である。
- 再現性: 時間上限付きの求解は環境や負荷で結果が変わる。製品のテストは単一ワーカー・乱数シード固定・決定的な時間上限で行う前提とする。
- 応答性: CP-SAT は既定で全コアを使う。ワーカー数に上限を設けても、求解中の解の通知 (コールバック) は GIL を取るため、通知の頻度と UI 側の処理量に注意する。
- 異常終了: ネイティブコードで異常終了するとアプリ全体が終了する。要件定義は別スレッドでの実行としており、別プロセス化は要件の変更になるため、本フェーズでは記録にとどめる。
- 依存の上限: ortools 9.15.6755 は `protobuf>=6.33.1,<6.34` を要求する。現在は 6.33.6 で解決できているが、将来、`protobuf>=6.34` を必要とする機能を追加する場合や ortools を更新する場合に制約を再確認する必要がある。`jpholiday` は必須依存なし、`openpyxl` は `et-xmlfile` を追加するため、10 件の追加パッケージを実装フェーズでも前提にする。
- 初回の読込時間: Microsoft Defender 等のスキャンで、展開直後の 1 回目が大きく遅くなることがある。要件定義 3.1 のとおり、ortools は生成を初めて実行するときに読み込む前提で評価する。
- 未導入環境: Sandbox / VM での確認を本フェーズで行わないため (P3)、ランナーに既定で入っているランタイムに依存している問題を見落としうる。SH-Phase 6 で必ず確認する。
- 未公表の祝日: `jpholiday` が生成できる将来年でも、春分の日・秋分の日を含む
  確定値は内閣府・国立天文台の公表後に確認する。製品は S7 の祝日編集で
  追加・削除・日付変更できることを前提とし、未公表値を確定として扱わない。
