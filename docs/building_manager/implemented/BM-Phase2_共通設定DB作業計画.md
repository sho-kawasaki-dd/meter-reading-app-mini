# BM-Phase 2 共通設定 DB 作業計画

- 作成日: 2026-11-28 ／ 状態: 完了 (2026-12-02)
- 正本: [業務日誌アプリ要件定義](../業務日誌アプリ要件定義.md) 3.2〜3.7 節・8 章 (D8・D11・D21〜D23・D35)、[検針の開発計画書](../../meter_reading/ローカル検針管理アプリ開発計画書.md) 7 章
- 着手条件: [BM-Phase 1](BM-Phase1_共通基盤作業計画.md) の共通入口・ロック・旧 DB 複製・復元後再起動を基準とする。PR #79 の `test (windows-latest)`・`test (ubuntu-latest)` 成功、Windows 手動業務確認、および Phase 1 計画書の凍結移動 (`implemented/`)・要件定義 3.1 節の照合を完了済み。

## 1. 目的と今回決めた操作

検針で使っている担当者と業務タイムゾーンを共通設定 DB に移す。利用者が移行前と同じ記録を参照でき、復元や移行が途中で止まっても、担当者と検針記録が異なる時点のまま業務を再開しないことを完了条件とする。

| 操作           | 2026-11-28 利用者確認                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| -------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| バックアップ   | 新たに利用者が作成する形式は共通設定 DB・検針 DB・`manifest.json` を収めた ZIP 1 ファイルに統一する。形式版は 1 とし、自動保全も原則同じ ZIP 形式で保存する。共通 DB 未作成で新ルートに旧 v1〜v6 検針 DB が存在する初回移行に限り、移行前の検針単体 DB を自動保全する。検針 DB 未作成の新規環境では共通設定 DB のみを収録した `format_version: 1` ZIP の作成・復元を許可する。旧 v1〜v6 の検針単体 DB は復元にも対応し、v7 以降の単体 DB は復元対象にしない。 |
| 復元後の再起動 | 復元完了後はどの入口から実行した場合も、常に共通入口 (アプリ選択画面) を開いて完了通知を表示する。                                                                                                                                                                                                                                                                                                                                                            |
| 共通設定       | 担当者と業務タイムゾーンは共通設定画面で編集する。検針の既存の編集入口からも同じ画面に案内し、二重のマスタを作らない。業務タイムゾーンは予定枠に加え、測定定義・割当・検針結果・交換・集計式版・初期既定 (`0001-01-01`) 以外のスケジュール／オフセット変更履歴が 1 件でもあれば変更不可とする。                                                                                                                                                               |
| 担当者         | 共通担当者の氏名は一意とし、別人の同名登録を許可しない。旧単体復元で対応表にない旧 ID を既存共通担当者へ対応付ける場合は 1 対 1 のみ許可し (複数旧 ID の統合禁止)、新規追加する担当者名が既存名や同一復元内の他の新規追加名と重複する場合は利用者が改名してから確定する。                                                                                                                                                                                     |
| 差出人         | 担当者の差出人メールアドレスは任意。今回から登録・変更・解除でき、旧担当者は未設定で移行する。前後の空白を除去し、空欄または規定の単一 ASCII メールアドレスを受け付ける。送付での利用は BM-Phase 8 とする。                                                                                                                                                                                                                                                   |

日誌 DB・日誌画面・3 DB の復元は Phase 3、メール作成・送付履歴は Phase 8。検針の締め時刻などアプリ固有の設定、旧保存先、インストーラーの名称・ガードは変更しない。

## 進捗と検証記録 (2026-12-02 完了時点)

2 章の各チェックボックスは機能単位の受入条件であり、複数 PR にまたがる。進捗はこの節で PR 単位に管理し、2 章のチェックは受入条件をすべて満たした時点で入れる。下表の「①-1」は 2 章 ① の 1 番目の項目を指す。

### PR 分割と状況

| PR     | ブランチ                                    | 範囲 (3 章の分割)                                                                                                                 | 主な受入条件 (2 章)                                | 状況                                                                        |
| ------ | ------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------- | --------------------------------------------------------------------------- |
| ① #83  | `feature/bm-phase2-common-db-foundation`    | 共通 DB・復旧基盤・起動ホスト引き上げ・CI ゲート拡張                                                                              | ①-1〜①-3、② の基盤部分                             | 完了 (2026-11-30 マージ済み)                                                |
| ②a #84 | `feature/bm-phase2-meter-v7common-settings` | 検針 v7 スキーマ・共通 DB 接続切替 (担当者・タイムゾーン)・共通設定画面、DB 状態判定表のうち移行不要の行                          | ①-4・①-6、③-1 の一部、③-3〜③-5                     | A〜E 完了 (必須 CI 成功、2026-12-01 マージ済み)                             |
| ②b #85 | `feature/bm-phase2-initial-migration`       | 初回移行 (Phase 1 新ルート v1〜v6・旧保存先複製) の v7 移行＋共通 DB 作成への接続、DB 状態判定表の移行 2 行 (②a の暫定中止を置換) | ①-5、③-1 の残り・③-2、② の初回移行経路             | A〜E 完了 (必須 CI 成功、2026-12-01 マージ済み)                             |
| ③ #86  | `feature/bm-phase2-zip-backup-restore`      | ZIP 作成・復元、自動保全 ZIP、共通バックアップ・復元画面、復元後のアプリ選択画面への再起動、②a の暫定 v7 単体復元の廃止           | ②-2 の ZIP 部分、②-3 の復元後再起動、④ の ZIP 部分 | A〜G 完了 (必須 CI 成功、2026-12-01 マージ済み)                      |
| ④ #87  | `feature/bm-phase2-legacy-restore`          | 旧検針 DB (v1〜v6) 単体復元                                                                                                       | ⑤、②-1 の旧単体復元経路、④-3 の旧単体部分          | A〜G 完了 (必須 CI 成功、2026-12-02 マージ済み)                             |

### PR #83 で完了済み (コードと対象テストで確認済み)

- [x] 保存先に `common/common.db`・`backups/safety/`・`recovery/pending.json` を定義した ([paths.py](../../../src/building_manager_mini/paths.py))。
- [x] 共通 DB v1 の DDL・版別検査・読取専用接続 ([schema.sql](../../../src/building_manager_mini/db/schema.sql)・[migrations.py](../../../src/building_manager_mini/db/migrations.py))。UUID 主キー・一意な氏名・有効状態・差出人、旧 ID 対応表 (一意キーと外部キー)、業務タイムゾーンを持つ。
- [x] 担当者・タイムゾーンの共通 Service / Repository ([settings_service.py](../../../src/building_manager_mini/core/settings_service.py)・[settings_repository.py](../../../src/building_manager_mini/db/settings_repository.py)) と差出人アドレス検証 ([sender_address.py](../../../src/building_manager_mini/core/sender_address.py))。既存アプリの業務フローには未接続。
- [x] 中断復旧基盤 ([db/recovery.py](../../../src/building_manager_mini/db/recovery.py)): SQLite backup による保全と SHA-256・サイズ記録、`pending.json` の原子的確定、進行中への更新、完了時の DB 検査と記録・保全の清掃、全対象の巻き戻し・再試行、副ファイル (`-wal` 等) の除去確認。自動保全はコールバック注入で、旧検針単体 `.db` (初回移行の例外) と `.zip` の拡張子・保存先を検査する。
- [x] 起動時の中断記録の検出・自動復旧と、記録・保全の検査失敗や復旧不能時に DB・画面を開く前に起動を禁止する処理。
- [x] 旧保存先から新ルートへの初回複製を中断記録の作成・完了検査・公開競合時の取消へ接続した ([app.py](../../../src/meter_reading_mini/app.py)・[legacy_migration.py](../../../src/meter_reading_mini/db/legacy_migration.py))。v7 移行・共通 DB 作成は②b の範囲。
- [x] 共通起動層 ([startup.py](../../../src/building_manager_mini/startup.py)) へ、共通 DB と登録アプリ DB の復旧登録・検証、全体ロックとインストーラーガードの取得 (競合時の解放)、保存先準備 → ログ初期化 → 復旧の順序を移した。検針 DB 検証とログ設定はアプリ側から注入する。
- [x] 未捕捉例外フックの登録・解除と QApplication の生成・終了管理を共通 UI ([error_handling.py](../../../src/building_manager_mini/ui/error_handling.py)・[application_host.py](../../../src/building_manager_mini/ui/application_host.py)) へ移した。
- [x] 初回複製の DB 公開直後と起動時の巻き戻し中に子プロセスを終了し、共通入口の再起動で DB を不存在状態へ戻してから選択画面へ進む実入口試験。
- [x] 共通基盤の層境界テスト (`core`/`db`/`ui` の依存方向・壁時計直呼び出し禁止)、CI の 90% カバレッジゲート (`settings.py`・`core/*`・`db/*`)。
- [x] 配布用 spec・`bundle-files.txt`・`source-files.txt`・`scripts/build_windows.py` への共通 DB スキーマと新規モジュールの追加、収録一覧の照合テスト。

### PR #83 の受入確認

アプリ登録契約と起動ホストの共通オーケストレーションを `building_manager_mini` 側へ移し、検針固有の起動処理は [runtime.py](../../../src/meter_reading_mini/runtime.py) に分離した。以下の A〜C は実装・対象テスト・配布検証を完了した。#83 の受入条件「既存入口を壊さず、後続機能を未接続の状態で安全に起動できる」を満たしている。②a・②b・③・④の機能は後続 PR の範囲であり、#83 の未完了項目ではない。

#### A. アプリ登録契約を定義する

2026-11-30 利用者確認: entry point は `run_app` ではなく、アプリの登録オブジェクトを返す関数を指す。共通ホストが登録情報を受け取り、起動全体を管理する。

- [x] `building_manager_mini` 側に登録契約 (Protocol またはデータクラス) を定義する。最低限、アプリ ID・表示名、復旧対象 DB の登録 (識別名・パス・検証関数)、画面オープナー、離脱確認、終了処理を含める。
- [x] 後続 PR で使う拡張点 (候補検査・業務整合性検査・業務日依存データ判定・共通設定保存後の再読込通知) は必要になる PR で契約へ追加する。未使用の既定実装は設けず、未定義のままとする。
- [x] entry point `building_manager_mini.application` を `run_app` から登録オブジェクトを返す関数へ変更し、共通ホストで各登録を読み込む。登録関数の読込・呼出しは DB を開かず、登録情報と処理の参照のみを返す。DB の準備・画面生成は全体ロック取得と中断復旧の後、アプリ選択時に行う。
- [x] 登録関数への変更に `pyproject.toml`・`packaging/meter_reading_mini.spec`・`scripts/build_windows.py` (`METER_READING_ENTRY_POINT`)・`bundle-files.txt` の照合を追随させる。登録の読込・不正な登録の拒否と、登録時に DB を開かないことをテストする。
- [x] 契約自体が Qt 以外の検針実装を import しないことを境界テストで検査する (共通基盤 → 検針の import 禁止は既存テストを維持)。

#### B. 起動ホストを共通基盤へ引き上げる

- [x] 共通基盤の [host_runner.py](../../../src/building_manager_mini/ui/host_runner.py) が保存先解決 → 再起動通知の取得・検証 → 全体ロック・インストーラーガード → 保存先準備・ログ・中断復旧 → 例外フック → QApplication → `ui_settings.json` 読込 → `ApplicationHostWindow` 生成・アプリ選択 → イベントループ → 終了処理を一続きで実行する。
- [x] 登録アプリの列挙・選択記憶 (`set_last_application`) と未登録 ID の拒否を共通ホストで行う。
- [x] 全体ロック・インストーラーガードの通常終了時・例外終了時の解放を共通ホストの `ExitStack` で管理する。正常終了・不正選択・起動失敗のテストで解放を確認する。
- [x] 検針 [app.py](../../../src/meter_reading_mini/app.py) は登録契約と薄い `run_app` 互換ラッパーに縮小した。検針 DB 準備・旧保存先からの初回複製 (中断記録接続を含む)・起動時処理・`MainWindow` 生成・検針固有 UI 設定・DB 検証は [runtime.py](../../../src/meter_reading_mini/runtime.py) に保持する。
- [x] 復元後の再起動受け口 (再起動通知の検証・完了通知の表示・`restart_application` 呼出し) を共通ホストへ移した。既存どおり復元後に検針画面を再表示することを復元・再起動テストで確認した。アプリ選択画面へ変更するのは③の範囲とする (2026-11-30 利用者確認)。
- [x] 旧 `uv run python -m meter_reading_mini` の案内終了と、旧 `METER_READING_MINI_DATA_DIR` のみ指定時の起動拒否 (ログ未作成) を維持するテストを実行した。
- [x] テスト用フックを `HostDependencies` と `MeterRuntimeDependencies` に移し、`run_app` は注入フックを持たない薄い互換ラッパーとした。既存起動・復元テストの検証内容を維持し、共通ホストのテストと検針ランタイムのテストへ振り分けた。
- [x] #83 では共通設定画面・一括バックアップ／復元画面のホスト入口 (メニュー等) を設けない。追加は②a・③の範囲とする。

#### C. 配布・検証

- [x] [verify_windows_exe.ps1](../../../scripts/verify_windows_exe.ps1) で `_internal/building_manager_mini/db/schema.sql` の同梱とソースとの SHA-256 一致を確認した。`common.db` の作成確認は共通 DB を実際に作る②a で追加する。
- [x] 起動ホスト移行後に Ruff 検査・整形確認、Pyright、`uv run pytest --cov` と各カバレッジゲート (共通 `paths.py`・`entrypoint.py`・`launcher.py`・`settings.py`・`core/*`・`db/*`、検針 `core/*`・`db/*`) を確認した。全テスト 1,974 件成功・1 件スキップ、総合カバレッジ 94%。
- [x] head `6872914` で `test (windows-latest)`・`test (ubuntu-latest)` が成功した ([CI run 46375674835](https://github.com/sho-kawasaki-dd/meter-reading-app-mini/actions/runs/46375674835))。
- [x] Windows exe を新しい出力先へ再ビルドし、一時保存先 (`BUILDING_MANAGER_MINI_DATA_DIR`) で直接起動した。アプリ選択 → 検針画面 → 終了・再起動、二重起動拒否、旧保存先からの初回複製のほか、集計・PNG、スマホシート、復元後再起動、タイムゾーン、空 DB、起動エラー通知を手動確認した。
- [x] PR #83 の Overview を更新し、本 PR の完了範囲・後続 PR へ分割した未実装機能・CI と手動確認の結果を明確にした。

### PR ②a のタスク

範囲は 2 章の ①-4・①-6・③-3〜③-5 と、③-1 の判定表のうち移行を伴わない行とする。各タスクは実装と対象テストの成功を確認してからチェックする。

#### 0. ②b・③ のマージまでの暫定動作 (2026-11-30 利用者確認)

利用者向けリリースは④の後に行う。そのため、以下の暫定動作が影響するのは開発中だけである。いずれも DB を変更せずに中止または拒否し、後続 PR で置き換える。

- v1〜v6 検針 DB (Phase 1 の新ルート、旧保存先からの複製元) は「未移行」として起動を中止する。v7 への移行は②b で接続する。②a と②b は 1 つの PR にまとめない。
- DB 状態判定表 (2 章 ③-1) のうち、移行を伴わない行 (新規環境・通常起動・共通あり／検針なし・異常 3 行) を②a で実装する。共通 DB がない状態の移行 2 行 (新ルート v1〜v6・旧保存先あり) は、②b まで「未移行」として中止する。
- 検針画面の単体バックアップ・復元は、v7 単体の作成・復元に限って暫定で残す。復元候補では共通 DB の担当者参照を検査する。この入口は③で廃止し、ZIP の作成・復元へ置き換える。

#### A. 検針 v7 スキーマと移行手順

- [x] 現行の [schema.sql](../../../src/meter_reading_mini/db/schema.sql) を `schema_v6.sql` へ凍結して `SCHEMA_SPECS[6]` に登録し、`schema.sql` を v7・`SCHEMA_VERSION = 7` とする。
- [x] v7 DDL では検針 `staff` 表と、その表への外部キーを削除する。`assignment_calculation_corrections.staff_id` は `TEXT NOT NULL` とし、UUID 形式の CHECK を付ける (`staff_name` は記録時の値として保持)。
- [x] 移行元系統 UUID の保持先を専用 1 行メタ表 `meter_app_metadata(singleton=1, source_series_id)` とし、DDL・版別検査に反映した。純粋な新規 v7 DB では行を作らず未設定とする。
- [x] v6 → v7 の専用移行関数を作る。系統 UUID と旧 ID→UUID 対応表を引数で受け取り、次を 1 トランザクションで行う: `staff_id` の置換、`staff` 表と `app.timezone.v1` の削除、系統 UUID の記録、`user_version` の更新、版別検査。対応表の欠落・不正 UUID・余分な対応は失敗とし、全体をロールバックする。この関数は汎用の `MIGRATIONS` には登録せず、`open_database()` からは呼べないようにする。
- [x] [open_database](../../../src/meter_reading_mini/db/migrations.py) の v1〜v6 自動移行 (`pre-migrate` バックアップを含む) を無効化し、専用の「未移行」例外で DB を変更せずに中止する。②b が一時候補に v1 → v6 の段階移行を適用できるよう、`migrate_schema` と既存の移行ステップは残す。
- [x] 移行のテストを追加する: v1〜v5 → v6 の既存ステップと v6 → v7 を順に適用した到達スキーマが、新規作成した v7 と一致すること。業務行・`staff_name`・`updated_by`・監査署名が変わらないこと。失敗時にロールバックされること。v1〜v6 を `open_database()` で開いても DB とバックアップ先が変わらないこと。
- [x] [bootstrap_seeds.py](../../../src/meter_reading_mini/db/bootstrap_seeds.py) と [repositories.py](../../../src/meter_reading_mini/db/repositories.py) から `app.timezone.v1` の初期投入と参照を削除する。当時の `db/restore.py` にあった旧 `staff` 件数参照は、v7 で意味を持つ値 (訂正記録の担当者参照件数など) へ置き換え、候補表示を合わせて直す。
- [x] 配布物を更新する: spec・`bundle-files.txt`・`source-files.txt`・`scripts/build_windows.py` に `schema_v6.sql` を追加する。[verify_windows_exe.ps1](../../../scripts/verify_windows_exe.ps1) の検針 DB 版の期待値を 6 から 7 に変え、#83 から引き継いだ `common.db` の作成確認を追加する。収録一覧の照合テストを通す。

#### B. 担当者・タイムゾーンを共通 DB へ接続する

- [x] 検針 `core` の `StaffRepository` Protocol を参照 (一覧・取得) だけに絞る。[StaffService](../../../src/meter_reading_mini/core/staff_service.py) は参照と有効性検査だけを担い、ID の検証を整数から UUID に変える。追加・改名・有効化／無効化は検針から削除する。検針 `core` からは `building_manager_mini` を import しない ([test_contract_boundaries.py](../../../tests/meter_reading_mini/test_contract_boundaries.py) を維持する)。
- [x] 共通 DB の読取専用接続 (`mode=ro`・`PRAGMA query_only = ON`) を使う担当者 Repository 実装を、組み立て層に置く。共通の `Staff` を検針の `StaffRecord` へ変換し、[app_context.py](../../../src/meter_reading_mini/app_context.py) で注入する。検針 Service が共通 DB に書き込まないことをテストする。
- [x] 担当者 ID を UUID のまま一貫して扱い、整数変換 (`_staff_numeric_id` 等) を削除する。対象は直接入力、スマホ取込の確定、計算設定の訂正、交換登録、交換履歴の編集、直前選択の記憶 ([staff_selection_memory.py](../../../src/meter_reading_mini/ui/staff_selection_memory.py))。各経路の保存直前に無効者・未登録 UUID を拒否することをテストする。
- [x] 検針の [TimezoneSettingsService](../../../src/meter_reading_mini/core/timezone_settings.py) を、共通 DB からタイムゾーンを読む提供関数に置き換え、検針側の `save_timezone` を削除する。予定生成・締め・集計・履歴・交換・スマホシート・画面表示に注入し、業務操作の開始時に読んだ値を操作中は変えない。操作中に共通設定が変わっても同じ値で処理を終えることをテストする。
- [x] 検針の業務日依存データ判定を Repository に追加する。対象表 7 種のいずれかに行がある場合と、既定日 (`0001-01-01`) 以外のスケジュール／オフセット変更履歴がある場合を「依存データあり」と判定する。表ごとに判定をテストし、初期既定だけの場合は「依存データなし」と判定されることも確認する。
- [x] [runtime.py](../../../src/meter_reading_mini/runtime.py) を変更し、検針選択時に共通 DB の読取接続を開く。終了時と復元時には、検針 DB と同じ `ExitStack` で閉じる。
- [x] 暫定の v7 単体復元の候補検査に、共通 DB の担当者参照検査を追加する。共通 DB に未登録の UUID を含む候補は、現行 DB を変更せずに拒否する。既存の復元・再起動テストを v7 前提に更新する。

#### C. DB 状態判定 (移行を伴わない行)

- [x] [判定関数](../../../src/building_manager_mini/startup.py) を共通基盤側に置き、検針 DB の版の検査を [検針登録側](../../../src/meter_reading_mini/runtime.py) から注入した。存在確認の失敗 (`OSError` 等) は「なし」とみなさず中止する。
- [x] 新規環境 (3 DB とも不存在) では、検針選択時に共通 DB を作成してから v7 検針 DB を作成する (系統 UUID は未設定)。D の共通設定入口から使う共通 DB のみの準備処理を実装・検証した。作成に失敗しても不完全な DB を残さない。
- [x] 共通 DB あり・検針 DB なしの場合は `staff_legacy_id_map` を確認する。`meter-reading` の移行記録があれば片側欠損として中止し、記録がなければ v7 DB を作成する。
- [x] 異常 3 行 (共通なし＋v7、共通あり＋旧保存先あり、共通あり＋v1〜v6) と暫定の移行 2 行では、DB を作成・複製・変更せずに中止し、エラーと復旧手順 (暫定の移行 2 行は②b で対応予定である旨) を表示する。旧保存先からの複製は開始しない。
- [x] `tmp_path` と一時保存先で判定表の各行を検証した。通常起動を繰り返しても UUID と対応表が増えず、中止時に既存 DB の内容と更新時刻が変わらず、新規 DB や副ファイルが作られないことを確認した。旧保存先複製の既存起動テストは暫定中止に更新し、既存の中断記録を起動時に復旧する試験は維持した。

Windows ローカル検証: `uv run pytest --cov` は 2,018 件成功・1 件スキップ (Windows の `time.tzset()` 非対応)。全体 94%、共通 DB 層 91% で、各 CI カバレッジ基準を満たした。Ruff・Pyright も成功。Windows exe の実行確認と必須 CI は E に残す。

#### D. 共通設定画面と入口

- [x] 登録契約 ([application_contracts.py](../../../src/building_manager_mini/core/application_contracts.py)) に 2 つの拡張点を追加する: 業務日依存データ判定 (DB 未作成なら「データなし」、検査不能・未移行なら変更拒否) と、共通設定保存後の再読込通知。検針の登録で両方を実装し、不正な登録の拒否もテストする。
- [x] 共通設定画面を `building_manager_mini/ui` に作る。担当者の一覧 (無効者の表示切替)、追加・改名・有効化／無効化・差出人の登録・変更・解除、コピー可能な UUID 表示、業務タイムゾーンの編集を備える。共通 DB の書込接続は、画面を開いている間だけ保持する。
- [x] 氏名の重複 (事前検査と `UNIQUE` 違反の変換)・差出人の形式不正・依存データありでのタイムゾーン変更は、理由付きの業務エラーとして表示し、共通 DB を変更しない。
- [x] 共通入口 (アプリ選択画面) に共通設定の入口を追加する。共通 DB がなければ、C の規則で作成してから開く。
- [x] 検針の既存入口を置き換える。マスタ管理の担当者タブ ([staff_master_page.py](../../../src/meter_reading_mini/ui/widgets/staff_master_page.py)) は編集機能を削除し、共通設定を案内して開くボタンにする。設定ダイアログの業務タイムゾーン欄にも、共通設定を開く導線を追加する。検針 UI は共通設定画面を直接生成せず、ホストから注入された呼出しで開く。
- [x] 保存後の再読込通知を受けて、開いている検針画面を即時に更新する。対象は担当者の選択欄 (直接入力・スマホ取込・交換・訂正) とタイムゾーンの表示。開いたままのダイアログで選択中の担当者が無効化された場合は、確定時の検査で拒否する。
- [x] [StaffComboBox](../../../src/meter_reading_mini/ui/widgets/staff_combo.py) と [assignment_correction_page.py](../../../src/meter_reading_mini/ui/widgets/assignment_correction_page.py) から `[ID: ...]` 表記を削除し、氏名だけを表示する。無効者を新規記録の選択肢に出さないこと、過去記録の表示名が改名後も変わらないことをテストする。
- [x] 次の UI テストを追加する: 共通入口と検針の両入口から共通設定を開けること、保存後に検針画面へ反映されること、依存データがある場合にタイムゾーンを変更できないこと。

共通ホストが検針を import せず C の準備処理を呼べるよう、登録契約に `prepare_common_settings` も追加した。②b ではこの呼出し先の暫定中止を初回移行へ置き換える。画面を開く呼出しはランタイム生成時にホストから注入し、[settings_context.py](../../../src/building_manager_mini/settings_context.py) が DB 接続の寿命と Service の組立を管理する。集計画面・検針履歴から開くマスタ管理にも同じ呼出しを引き継ぐ。氏名だけの選択肢表示は B の実装を維持し、今回の再読込テストでも確認した。

Windows ローカル検証: `uv run pytest --cov --cov-report=term:skip-covered -q` は 2,039 件成功・1 件スキップ (Windows の `time.tzset()` 非対応)、総合カバレッジ 94%。各 CI カバレッジゲート、Ruff 検査・整形確認と Pyright も成功。書込接続の解放、全担当者選択欄への改名・無効化の反映、過去結果の不変、開いたままの直接入力ダイアログで無効化された担当者の確定拒否、未移行 v1〜v6 の非変更拒否、実登録の依存判定によるタイムゾーン変更拒否を検証した。この検証記録時点では E の Windows exe 手動確認・必須 CI・PR は未実施。

#### E. 品質ゲート・配布検証・PR

- [x] 層境界テストを更新する。検針 `core` が `building_manager_mini` に依存しないこと、共通基盤が検針を import しないこと、共通の `ui → core → db` と Qt 非依存を確認する。
- [x] Ruff の検査・整形確認、Pyright、`uv run pytest --cov`、各カバレッジゲート (共通: `paths.py`・`entrypoint.py`・`launcher.py`・`settings.py`・`core/*`・`db/*`、検針: `core/*`・`db/*`) を確認する。
- [x] Windows exe を新しい出力先へ再ビルドし、一時保存先で手動確認する。確認項目: 新規環境での `common.db` と v7 DB の作成、共通設定の両入口、担当者の追加・改名・無効化の検針画面への反映、依存データ作成後のタイムゾーン変更拒否、v1〜v6 DB と異常状態での中止 (DB が変わらないこと)、暫定の v7 単体復元と再起動。
- [x] 必須 CI (`test (windows-latest)`・`test (ubuntu-latest)`) の成功を確認する。PR の Overview には、0 の暫定動作と②b・③への引継ぎを明記する。
- [x] 本節と PR 表の状況を更新する。2 章の ①-4・①-6・③-3〜③-5 を受入条件と照合し、満たした項目にチェックを入れる。

E の検証記録 (Windows ローカル): 層境界テストに、検針 UI が共通 DB・共通設定 Service・共通設定画面を直接 import せずホストのコールバック経由で開くことの検査を追加した。Ruff の検査・整形確認と Pyright (0 件) が成功し、`uv run pytest --cov` は 2,040 件成功・1 件スキップ (Windows の `time.tzset()` 非対応)、総合カバレッジ 94%。各カバレッジゲートは検針 `core` 96%・`db` 91%、共通 `paths.py` 95%・`entrypoint.py` 97%・`launcher.py` 100%・`settings.py` 95%・`core` 99%・`db` 91% で 90% 以上。Windows exe は新しい出力先 (`dist/pyinstaller/meter-reading-mini-ae78203f…`) へ再ビルドし、`scripts/verify_windows_exe.ps1` が全項目成功した (共通 DB DDL 収録、新規環境での検針 v7・共通 v1 作成、v7 単体バックアップ・復元・再起動、タイムゾーン切替等)。この際、月初は集計画面の既定期間に過去の実測が含まれない日付依存の失敗と、v7 で削除した `staff` 表を参照する復元確認を修正した (集計開始日に `aggregationStartDate` を付与し、復元確認は `meter_app_settings` の印で判定)。#84 の必須 CI (`test (windows-latest)`・`test (ubuntu-latest)`) も成功した。一時保存先での手動確認では、アプリ選択画面からの共通設定で `common.db` のみが作成されること、担当者の追加・改名・無効化がマスタ管理・選択欄へ即時反映されること、設定ダイアログからのタイムゾーン変更 (依存データなしで保存・表示更新、依存データ作成後は拒否し共通 DB 不変)、共通 DB なし＋新ルート v6・共通 DB なし＋v7・共通 DB あり＋v6・共通 DB あり＋旧保存先・移行記録ありで検針 DB 欠損の各状態でエラー表示して選択画面に留まり DB が変わらないことを確認した。2 章 ③-1 は移行 2 行が②b で置換されるため未チェックとする。

### PR ②b のタスク

範囲は 2 章の ①-5、③-1 の移行 2 行 (②a の暫定中止の置換)・③-2、② の初回移行経路とする。ブランチは `feature/bm-phase2-initial-migration`。各タスクは実装と対象テストの成功を確認してからチェックする。

#### 0. 着手条件と方針

- 着手は②a のマージ後とする。②a の DB 状態判定 (C)・共通設定画面の入口 (D)・登録契約の拡張点を前提とし、②a の暫定中止 (移行 2 行) をこの PR で置き換える。
- 移行は検針選択時と共通設定を開いた時の早い方で 1 回だけ実行する。どちらの入口でも同じ移行手順を呼び、完了まで業務画面・共通設定画面を開かない。
- 候補は一時ディレクトリで作成・検査し、現行 DB と旧保存先の原本は候補の作成中に変更しない。反映順は共通 DB → 検針 DB とし、中断時は②の手順で両 DB を操作前の状態 (新規作成分は不存在) に戻す。
- 旧担当者は氏名で統合せず、旧 ID ごとに新しい UUID を割り当てる。共通側の氏名検証 (前後空白の除去・必須・一意) に違反する場合 (空白のみ、除去後の重複など) は、自動改名・統合をせず移行失敗として通知する。
- 検針 `core` は `building_manager_mini` を import しない境界を維持する。候補作成の組立 (共通 DB の作成と v6 → v7 の対応表受け渡し) は組み立て層 ([runtime.py](../../../src/meter_reading_mini/runtime.py) 等) で行う。

#### A. 移行候補を作る (DB 非公開の純粋な処理)

- [x] 検針 `db` に、旧 DB (v1〜v6) を読取専用で開き、版・スキーマ・SQLite 整合性を検査してから一時ディレクトリへ backup API で複製し、`migrate_schema` で v6 まで段階移行する関数を作る。v7 以上・未対応版・スキーマ不正は既存の例外で拒否する。原本と一時候補以外に書き込まないことをテストする。
- [x] v6 候補から旧 `staff` 全件 (無効者・未参照者を含む: ID・氏名・有効状態) と `meter_app_settings` の `app.timezone.v1` を読み出す関数を作る。タイムゾーンは未設定なら `Asia/Tokyo` とし、不正な値は移行失敗とする。旧氏名の前後空白除去後の空・重複を、この段階で検出して理由付きで拒否する。
- [x] 共通 `db` の [settings_repository.py](../../../src/building_manager_mini/db/settings_repository.py) に、旧 ID 対応表の追加・参照 (`source_application`・`source_database_id` 単位の一覧と `meter-reading` の移行記録有無) を追加する。共通 Service / Repository は担当者・対応表・タイムゾーンを 1 トランザクションで登録できるようにし、失敗時はロールバックする。
- [x] 組み立て層で、系統 UUID と旧 ID ごとの担当者 UUID を発行し、一時ディレクトリに共通 DB 候補 (v1 スキーマ・担当者・`staff_legacy_id_map`・タイムゾーン) を作る。続けて v6 候補に [migrate_v6_to_v7](../../../src/meter_reading_mini/db/migrations.py) を同じ系統 UUID と対応表で適用する。
- [x] 両候補を再オープンして検査する: 各 DB の版別スキーマ・業務整合性、訂正記録の `staff_id` がすべて共通担当者に存在すること、対応表が旧 `staff` 全件と 1 対 1 で一致すること、`meter_app_metadata.source_series_id` と対応表の `source_database_id` が一致すること。この DB 間参照検査は完了時の `validate_set` でも再利用する。
- [x] 候補作成のテストを追加する: v1〜v6 の各版から作った候補が、新規作成した v7・共通 v1 と同じスキーマになること。業務行・`staff_name`・`updated_by`・監査署名が変わらないこと。無効者・未参照者も移行されること。タイムゾーンの継承・未設定時の既定・不正値の拒否。氏名の空・重複の拒否。どの失敗でも原本が変わらず一時ディレクトリが残らないこと。

A の検証記録 (Windows ローカル): [候補作成](../../../src/meter_reading_mini/initial_migration.py) は、[旧 DB の複製・設定読取](../../../src/meter_reading_mini/db/legacy_migration.py) と共通設定登録を組み合わせ、検査済みの候補を一時領域の寿命内だけ返す。候補と反映後の DB に同じ `validate_set` を使用できる。v1〜v6・確定済み WAL の移行、原本・旧バックアップの不変、一時領域の清掃、参照切れ・業務値不正の拒否、担当者対応表とタイムゾーンのロールバックを含む対象 269 件が成功した。現行 DB への公開・復旧および起動への接続は B・C で実施する。

#### B. 保全・反映・完了を復旧基盤へ接続する

- [x] [recovery.py](../../../src/building_manager_mini/db/recovery.py) の初回移行を、変更対象 `common`・`meter-reading` の 2 DB に対応させる。`cancel_unpublished_initial_migration` は、旧保存先からの複製で両 DB とも元々不存在の記録だけを取消対象に広げる。それ以外の記録・段階での取消は従来どおり拒否する。記録の検査・取消・巻き戻しの各テストを 2 DB 版に更新する。
- [x] Phase 1 新ルート v1〜v6 の経路: 候補の作成・検査後に、全体ロック下で検針・共通 DB の接続がないことを確認し、`prepare_operation` (`initial_migration`) で旧検針単体 DB を自動保全する (共通 DB は不存在と記録)。`mark_operation_applying` の後、共通 DB を公開 → 検針 DB を置換する。置換の前に現行検針 DB のチェックポイントを取り、`-wal`・`-shm`・`-journal` の除去を確認する。`complete_operation` で両 DB と DB 間参照を検査してから記録を解除する。
- [x] 旧保存先からの複製経路: [legacy_migration.py](../../../src/meter_reading_mini/db/legacy_migration.py) の `_copy_and_validate` における v1〜v6 の `UnmigratedDatabaseError` 中止を、A の候補作成へ置き換える。旧ロック取得・探索条件・原本非変更の Phase 1 契約は維持する。両 DB とも不存在のため自動保全は作らない。公開は 2 DB とも `os.link` で行い、どちらかが公開時に既存なら取消して両方を元の状態に戻す。旧保存先の DB が v7 以上の場合は、共通 DB のない v7 (判定表の異常行) を作らないよう、複製せずに中止する。
- [x] 自動保全・反映・完了のいずれかで失敗した場合、反映済みの DB を含めて全対象を保全時点へ戻すことを確認する。巻き戻しができない場合は通常起動を禁止し、対象・保全先・手順を表示する。

B の検証記録 (Windows ローカル): 候補作成と反映手順を、検針の組み立て層 [initial_migration.py](../../../src/meter_reading_mini/initial_migration.py) に集約した (A の候補作成もここへ移動し、`runtime.py` の公開名は変えず参照だけを置き換えた)。`migrate_current_root_database` は新ルート経路、`migrate_legacy_root_database` は旧保存先経路で、どちらも `prepare_operation` → `mark_operation_applying` → 公開 → `complete_operation` の順に進み、いずれかの段階の失敗で `recover_pending` により全対象を保全時点へ戻す。戻せない場合は `PendingRecoveryError` を送出し、記録と保全を残す。旧保存先経路の公開は `os.link` で共通 DB → 検針 DB の順とし、候補側の名前を除いて単独ファイルにする (リンク数 1 を要求する完了検査のため)。競合時は公開済みの側を除去してから記録を取り消す。移行前の v1〜v6 DB を保全・巻き戻し・復旧後に検査できるよう、[validate_meter_reading_database](../../../src/meter_reading_mini/runtime.py) は v7 未満では v6 までの経路・事前検査だけを確認する。新ルート経路の失敗 5 箇所 (進行中更新・チェックポイント・共通 DB 公開・検針 DB 置換・完了検査)、旧保存先経路の失敗 3 箇所 (進行中更新・公開・完了検査)、巻き戻し不能、旧 DB が v7 以上の拒否、競合の取消、保全準備の失敗を `tests/meter_reading_mini/test_initial_migration.py`・`test_legacy_migration.py`・`tests/building_manager_mini/test_recovery.py` で検証した。起動経路・共通設定の入口への接続と通知は C、子プロセス強制終了の実入口試験は D に残す。`uv run pytest --cov` は 2,091 件成功・1 件スキップ (Windows の `time.tzset()` 非対応)、総合 94%、検針 `core` 96%・`db` 91%、共通 `core` 98%・`db` 91% で、Ruff・Pyright も成功した。

#### C. 起動経路と DB 状態判定へ接続する

- [x] ②a で暫定中止にした移行 2 行 (共通なし＋新ルート v1〜v6、共通なし＋新ルートなし＋旧保存先あり) を、B の移行手順へ置き換える。異常 4 行 (共通なし＋v7、共通あり＋検針なし＋移行記録あり、共通あり＋旧保存先あり、共通あり＋v1〜v6) の中止は維持する。
- [x] ②a D で追加した登録契約の `prepare_common_settings` を、共通入口からも初回移行を要求する処理へ接続する (共通基盤は検針の実装を import しない)。共通設定を開く前に状態判定を行い、移行行なら検針の登録経由で同じ移行手順を実行してから画面を開く。移行に失敗した場合は共通設定画面を開かず、共通 DB を作成しない。
- [x] 移行の前後を利用者に知らせる。旧保存先からの複製では開始前に確認を表示し、取消時は DB を作成・変更せずに中止する。完了時は、旧 DB と旧バックアップを変更していないこと、以後の旧版入力が反映されないこと、(新ルート経路では) 自動保全先を通知する。失敗時は理由・原本が変わっていないこと・再試行手順を表示する。
- [x] 移行完了後の再起動で、状態判定が通常起動になり、UUID・対応表・系統 UUID が増えないことを確認する。②a で中止に変えた旧保存先複製・起動のテストを、移行成功の期待へ戻して更新する。

C の検証記録 (Windows ローカル): 共通起動層の [prepare_common_database](../../../src/building_manager_mini/startup.py) は、移行行 (新ルート v1〜v6・旧保存先 v1〜v6) の状態だけを `initial_migration` コールバックへ渡し、完了後に状態を再判定して通常起動でなければ中止する。コールバック未登録の場合は従来どおり DB を変更せず中止する。検針側は [run_initial_migration](../../../src/meter_reading_mini/initial_migration.py) で B の `migrate_current_root_database`・`migrate_legacy_root_database` を呼び、[runtime.py](../../../src/meter_reading_mini/runtime.py) の `prepare_meter_common_database` を検針選択 (`open_screen`) と登録契約の `prepare_common_settings` (共通設定の入口) の両方へ接続した。確認・完了通知は [initial_migration_dialogs.py](../../../src/meter_reading_mini/ui/initial_migration_dialogs.py) に置き、`MeterRuntimeDependencies` から差し替えられる。旧保存先の複製は開始前に確認し、取消時は DB・記録を作らない。失敗時は理由に「原本の状態」と再試行手順を付けて通知し、共通設定画面を開かず共通 DB も作らない。移行行の起動・共通設定入口・取消・失敗・再起動後の不変を `tests/meter_reading_mini/test_app.py`・`test_initial_migration.py`・`test_common_settings_integration.py`・`tests/building_manager_mini/test_startup.py` で検証した。`uv run pytest --cov` は 2,102 件成功・1 件スキップ (Windows の `time.tzset()` 非対応)、総合 94%、Ruff・Pyright も成功した。子プロセスの強制終了試験は D、exe 検証と PR は E に残す。

#### D. 中断・失敗時の実入口試験

- [x] 子プロセスを強制終了する試験を、新ルート経路と旧保存先経路の両方で追加する。終了させる時点: 自動保全確定前 (新ルート経路)、進行中記録確定直後、共通 DB 公開直後 (1 DB 反映直後)、検針 DB 反映後の最終検査前、起動時の復旧途中。いずれも共通入口からの再起動で、両 DB の内容・存在状態・残存 WAL 除去が操作前と一致すること、復旧完了前に業務画面と共通設定画面が開かないことを確認する。
- [x] 保全の破損 (SHA-256・サイズの不一致)・記録の破損では通常起動せず、記録と保全が残ることを確認する。公開時の競合と、候補作成・検査の各失敗では原本が変わらないことを確認する。

D の検証記録 (Windows ローカル): [test_initial_migration_process.py](../../../tests/meter_reading_mini/test_initial_migration_process.py) が、共通入口 (`building_manager_mini` の `__main__`) を子プロセスで起動し、移行の各段階で `os._exit` により強制終了する。新ルート経路は自動保全確定直後・進行中記録確定直後・共通 DB 公開直後・完了検査直前、旧保存先経路は後ろ 3 点で終了し、各時点で記録・両 DB の存在状態が狙った段階であることを確認した上で、アプリ選択画面だけの再起動で操作前の内容 (`iterdump` 一致)・副ファイルなし・記録と保全の清掃・旧 DB の不変を確認する。続けて検針を選択して移行が完了することも確認した。起動時の復旧途中 (共通 DB の除去直後) の強制終了は両経路で行い、QApplication 生成前 (画面を開く前) に終了すること、再々起動で復旧が完了することを確認した。保全の 1 バイト改変・1 バイト切詰め・中断記録の破損は、起動を禁止して (終了コード 1、QApplication 未生成) 記録・保全・両 DB を変更せず、元の内容へ戻すと次の起動で復旧できることを確認した。候補作成の失敗 (旧氏名の重複) は両経路で原本が変わらず DB・記録・一時領域が作られないこと、旧保存先経路の公開競合は競合先の DB を保持し旧 DB が変わらないことを確認した。対象 15 件が成功し、Ruff・Pyright も成功した。自動保全確定直後 (中断記録の確定前) の強制終了では、記録のない保全ディレクトリと自動保全 `.db` が残るが、復旧対象ではなく再実行は成功する。

#### E. 品質ゲート・配布検証・PR

- [x] 層境界テストを維持・更新する (検針 `core` → 共通基盤の import 禁止、共通基盤 → 検針の import 禁止、Qt 非依存・壁時計直呼び出し禁止)。新規モジュールを配布用 spec・`bundle-files.txt`・`source-files.txt`・`scripts/build_windows.py` に追加し、`test_distribution_build.py` を通す。
- [x] Ruff の検査・整形確認、Pyright、`uv run pytest --cov`、各カバレッジゲート (共通: `paths.py`・`entrypoint.py`・`launcher.py`・`settings.py`・`core/*`・`db/*`、検針: `core/*`・`db/*`) を確認する。
- [x] Windows exe を新しい出力先へ再ビルドし、一時保存先で手動確認する。確認項目: 新ルート v6 DB と旧保存先 v1〜v6 DB からの移行 (検針選択・共通設定の両入口から)、移行後の担当者一覧 (無効者を含む)・過去記録の表示名・タイムゾーン、自動保全 `.db` の作成、旧 DB と旧バックアップの不変、再起動時に再移行されないこと、異常状態での中止。
- [x] 必須 CI (`test (windows-latest)`・`test (ubuntu-latest)`) の成功を確認する。PR の Overview に、置き換えた②a の暫定動作と③・④への引継ぎ (自動保全 `.db` の復元は④) を明記する。
- [x] 本節と PR 表の状況を更新する。2 章の ①-5・③-1・③-2 と ② の初回移行経路を受入条件と照合し、満たした項目にチェックを入れる。

E の検証記録 (Windows ローカル): 層境界テスト ([test_contract_boundaries.py](../../../tests/meter_reading_mini/test_contract_boundaries.py)) に、組み立て層の [initial_migration.py](../../../src/meter_reading_mini/initial_migration.py) が `ui`・PySide6 を import しないことと、壁時計を直接呼ばないことを追加した (検針 `core`・`db` → 共通基盤の import 禁止、共通基盤 → 検針・Qt の import 禁止は既存の検査で維持)。配布許可リスト `packaging/source-files.txt` に未登録だった `test_initial_migration_process.py` を追加し、`test_distribution_build.py` が成功した (新規ソースは src 配下で、spec・`bundle-files.txt` の追加は不要)。Ruff の検査・整形確認と Pyright (0 件) が成功し、`uv run pytest --cov` は 2,118 件成功・1 件スキップ (Windows の `time.tzset()` 非対応)、総合カバレッジ 94%。各カバレッジゲートは検針 `core` 96%・`db` 91%、共通 `paths.py` 95%・`entrypoint.py` 97%・`launcher.py` 100%・`settings.py` 95%・`core` 98%・`db` 91% で 90% 以上。Windows exe は新しい出力先 (`dist/pyinstaller/meter-reading-mini-5f39dff3…`) へ再ビルドし、[verify_windows_exe.ps1](../../../scripts/verify_windows_exe.ps1) の旧「未移行で中止」の検証を次の内容へ置き換えて全項目成功した。(1) 旧保存先 v6 DB (担当者 2 名 [無効者を含む]・タイムゾーン `America/New_York`) を、アプリ選択画面の「開く」から確認ダイアログ → 移行 → 完了通知で移行し、検針 v7・共通 v1・担当者・対応表と系統 UUID の一致・タイムゾーン・旧 DB の SHA-256 不変・旧保存先の副ファイルなし・自動保全 `.db` なしを確認した。(2) 再起動で担当者 UUID・対応表・系統 UUID が変化せず、確認ダイアログも出ないことを確認した。(3) 新ルート v6 DB を、アプリ選択画面の「共通設定」から移行し (確認なし)、移行前の v6 DB が `backups/initial-migration-*.db` に 1 件保全されること、共通設定画面が開くこと、再起動後の検針画面でタイムゾーンが継承されることを確認した。(4) 共通 DB なし＋v7 は共通 DB を作成せず通知して中止することを確認した。既存の新規環境・バックアップ・復元・タイムゾーン等の検証も引き続き成功した。PR #85 の必須 CI (`test (windows-latest)`・`test (ubuntu-latest)`) も成功した。PR の Overview に、置き換えた②a の暫定動作と③・④への引継ぎを記載した。2 章の ①-5・③-1・③-2 を受入条件と照合してチェックした。② の初回移行経路は本 PR で満たしたが、②-2 の ZIP 部分と組復元は③・④に残るため、② の各項目は未チェックとする。

### PR ③ のタスク

範囲は 2 章の ②-2 (自動保全 ZIP)・②-3 の復元後再起動、④ (ZIP の作成・復元、共通のバックアップ・復元画面、アプリ選択画面への再起動)、②a の暫定 v7 単体復元の廃止とする。旧 v1〜v6 検針単体の復元 (2 章⑤) は④で扱う。ブランチは `feature/bm-phase2-zip-backup-restore` (予定)。各タスクは実装と対象テストの成功を確認してからチェックする。

#### 0. 着手条件と方針 (2026-12-01 利用者確認)

- 着手は②b のマージ後とする。[recovery.py](../../../src/building_manager_mini/db/recovery.py)・[runtime.py](../../../src/meter_reading_mini/runtime.py)・DB 状態判定・登録契約を②b と共有するため、並行して進めない。②a の共通設定画面の入口と、②b の初回移行 (検針選択時と共通設定を開いた時の早い方で 1 回) を前提とする。
- ZIP の作成・復元、自動保全、復元後再起動のオーケストレーションは `building_manager_mini` に置く。検針は登録契約の拡張点 (識別名・候補検査・業務整合性検査・DB 間参照検査) で接続し、共通基盤は検針の Repository・UI を import しない。
- DB 状態判定表の異常行 (片側欠損・移行状態の不整合・未移行不整合) でも、共通入口のバックアップ・復元画面から ZIP の復元だけを実行できる。このとき業務画面・共通設定画面・ZIP 作成は開かない。復元成功後の再起動で状態判定をやり直す。
- ③のマージから④のマージまでの間は、v1〜v6 検針単体 DB を復元する入口がない。`.db` ファイルを選んだ場合は、v1〜v6 であっても「単体復元は未対応」として DB を変更せずに拒否し、v1〜v6 は④で対応予定である旨を表示する。利用者向けリリースは④の後のため、影響は開発中に限る。

#### A. ZIP 形式と作成 (DB 非公開の処理)

- [x] `building_manager_mini/core` に ZIP 形式の契約を定義する。manifest には形式名、`format_version: 1`、種別 (利用者用／自動保全)、作成時刻 (UTC)、アプリ版、DB ごとの識別名・ZIP 内パス (識別名から決まる固定パス)・スキーマ版・SHA-256・サイズを記録する。manifest は未知キー・重複キーを拒否する厳格なモデルとし、Qt と sqlite3 に依存させない。
- [x] 登録契約 ([application_contracts.py](../../../src/building_manager_mini/core/application_contracts.py)) にバックアップ対象 DB の拡張点を追加する。内容は識別名・現行パス・スキーマ版の読取、一時コピーでの候補移行と版別検査、業務整合性検査 (Decimal 値・状態と値の対応・交換境界)、共通 DB 候補との DB 間参照検査 (担当者 UUID・系統 UUID・タイムゾーン) とする。検針側は当時の `db/restore.py` にあった検査と②b の DB 間参照検査を再利用し、組み立て層で提供する。不正な登録を拒否することもテストする。
- [x] 共通 `db` に ZIP 作成関数を作る。各 DB を読取専用で開き、`sqlite3.Connection.backup()` で一時ディレクトリへ取得する。続けて単独ファイル化 (`journal_mode = DELETE`)・版別検査・DB 間参照検査を行ってから manifest を作り、`.partial` へ書き込んで `fsync` する。完成した ZIP を B の検査で再検査し、`os.replace` で確定する。共通 DB は必須とし、検針 DB は作成済みの場合だけ収録する。失敗時は `.partial` と一時ファイルを残さず、既存ファイルを上書きしない。
- [x] ZIP 作成のテストを追加する。確認内容は、2 DB ZIP・共通 DB のみ ZIP の manifest と実体の一致、WAL 内のコミット済みデータが収録されること、各段階 (取得・検査・書込・再検査・確定) の失敗で成果物と `.partial` が残らないこと、作成中に現行 DB が変わらないこと。

A の検証記録 (Windows ローカル): ZIP 形式の契約は [backup_bundle.py (core)](../../../src/building_manager_mini/core/backup_bundle.py) に置き、`BundleManifest`・`BundleDatabase` は未知キー・型違い (strict)・重複キー・規定外の ZIP 内パス (`<識別名>.db` のみ)・共通 DB 欠落・識別名重複を拒否する。作成時刻は UTC の `YYYY-MM-DD HH:MM:SS` で、時刻は呼び出し側から注入する。同ファイルの `inspect_bundle_archive` は、作成直後の再検査として項目一覧 (ディレクトリ・同名・manifest 外・欠落)・manifest・サイズ・SHA-256 の一致を確認する。展開サイズの上限・空き容量・対応版・復元候補の検査は B で、この検査を拡張する。バックアップ対象 DB の拡張点は登録契約の `BackupDatabase` (識別名は `ApplicationRegistration.backup_databases` が返す対応表のキー) とし、`validate_backup_databases` が識別名・予約名 `common`・型・パス重複を検査する。共通 DB の登録は [startup.py](../../../src/building_manager_mini/startup.py) の `register_backup_databases` が先頭に追加する。検針は [runtime.py](../../../src/meter_reading_mini/runtime.py) の `meter_backup_databases` で v7 の読取・検査・業務整合性検査 (`validate_meter_reading_database`) と、②b の訂正記録の担当者参照検査 (`require_correction_staff_in_common`。`InitialMigrationCandidates.validate_set` と共有) を提供する。系統 UUID の整合は復元の照合規則を決める④で追加する。[backup_bundle.py (db)](../../../src/building_manager_mini/db/backup_bundle.py) の `create_backup_bundle` は、読取専用接続・`backup()`・`journal_mode = DELETE`・版別検査・DB 間参照検査・`.partial` の `fsync`・再検査・`os.replace` の順に進み、保存先に同名のファイルがあれば上書きしない。`tests/building_manager_mini/test_backup_bundle.py`・`tests/meter_reading_mini/test_backup_registration.py` を追加し、`uv run ruff check`・`ruff format --check`・`uv run pyright` が成功し、`uv run pytest --cov` は 2,177 件成功・1 件スキップ (Windows の `time.tzset()` 非対応)、総合 94%、共通 `core` 98%・`db` 92%、検針 `core` 96%・`db` 91% だった。自動保全 ZIP への接続は C、画面は D に残す。

#### B. ZIP の検査と復元候補 (DB 非公開の処理)

- [x] 展開前に ZIP の構造を検査する。項目一覧と manifest を照合し、形式名・`format_version`・種別の不正、`common` 欠落、DB の重複、未知の DB、規定外パス・絶対パス・`..`・ディレクトリ項目、manifest 外のファイルを拒否する。展開では manifest のサイズを上限として読み、超過した時点で中止する。展開後は SHA-256・サイズ・未対応版を検査する。
- [x] 空き容量を事前に確認する。一時展開・`safety/` への保全・自動保全 ZIP の見込み合計に安全マージンを加えた量を、`shutil.disk_usage` (テスト時に注入可能) で確認する。不足時は何も作らずに中止する。
- [x] 復元候補を作る。順序は、読取専用検査 → 一時コピーでの移行 (現時点で受理するのは共通 v1・検針 v7。将来版の段階移行の受け口とする) → 各 DB の業務検査 → 共通担当者参照・タイムゾーンの全件照合 とする。ZIP に含まれない現行 DB がある場合 (例: 共通 DB のみ ZIP を検針 DB あり環境へ復元) は、その DB を置換対象にしない。代わりに現行 DB を読取専用で開き、候補の共通 DB との担当者参照・タイムゾーンの整合を置換前に検査し、不整合なら拒否する。タイムゾーンは、現行 DB に業務日依存データがあれば一致を必須とする。
- [x] DB を変更しない復元プレビューを返す。内容は ZIP の種別・作成時刻・アプリ版、DB ごとの版・件数・警告、置換する DB と置換しない DB、自動保全の作成有無とする。復元元の変更・再選択・検査失敗では旧プレビューと候補を破棄する。確定時は、プレビューした ZIP そのもの (ファイル識別とハッシュの一致) を再検証してから反映する。
- [x] 検査のテストを追加する。上記の各拒否項目に加え、別組の DB の混入 (系統 UUID・担当者参照の不一致)、担当者参照切れ、空き容量不足、宣言サイズを超える展開、共通 DB のみ ZIP の整合・不整合を確認する。いずれの場合も現行 DB と保存先が変わらず、一時ファイルが残らないこと。

B の検証記録 (Windows ローカル): [backup_bundle.py (core)](../../../src/building_manager_mini/core/backup_bundle.py) で展開前の構造検査を分離し、[backup_bundle_restore.py](../../../src/building_manager_mini/db/backup_bundle_restore.py) に容量見積もり・サイズ上限付き展開・SHA-256 検証・候補移行／業務検査・プレビュー・確定直前の再検証を実装した。容量は ZIP 展開・対象 DB の safety 保全・現行 DB 全体の自動保全 ZIP・対象外 DB の読取スナップショットと、1 MiB または 10% の大きい方の余裕を加えて確認する。異常状態で自動保全 ZIP を作らない条件・安全保全の保持・通知内容は C で確定した。現行 DB は WAL を含む一時読取スナップショットで検査し、担当者参照・タイムゾーン・検針系統 UUID の不一致、復元元や対象外 DB の変更時に候補を破棄する。検針側の系統 UUID と共通 DB の担当者対応表の照合を [runtime.py](../../../src/meter_reading_mini/runtime.py) に追加した。全体 `uv run pytest --cov` は 2,194 件成功・1 件スキップ (Windows の `time.tzset()` 非対応)、総合カバレッジ 94%、新規復元モジュール 91%。実接続を通す復元候補テスト追加後の対象テストは 23 件成功した。`uv run ruff check`・`uv run ruff format --check`・`uv run pyright` と配布許可リストを含むテストも成功した。

#### C. 自動保全 ZIP と組復元の反映 (復旧基盤への接続)

- [x] [prepare_operation](../../../src/building_manager_mini/db/recovery.py) の `create_and_verify_backup` に自動保全 ZIP の作成を接続する。保全済みのスナップショットから A の作成関数で自動保全種別の ZIP を作り、`.partial` 経由で `backups/` 直下に確定する。返す前に B の検査で復元できることを確認する。ファイル名には操作 ID を含めて一意にする。
- [x] 異常状態の扱いは利用者確認 (2026-12-01) により、共通 DB がなく検針 v7 のみがある場合と、共通 DB と検針 v1〜v6 が併存する場合の両方で自動保全 ZIP を作成せず、安全保全だけを成功後も保持する方針にした。通知文も 2 章 ②-2 に記録した。
- [x] 組復元の反映手順を共通基盤に作る。手順は次のとおり。
  1. 全体ロック下で未保存編集を解決し、全登録アプリを終了する (検針 DB と、共通 DB の読取・書込の全接続を閉じる)。
  2. 候補を再検証する。
  3. `prepare_operation` (`restore_bundle`。対象は ZIP に収録された DB) を実行し、`mark_operation_applying` で進行中にする。
  4. 共通 DB → 検針 DB の順に、チェックポイントと副ファイルの除去を確認してから置換する。不存在だった DB は新規に公開する。
  5. `complete_operation` で版・業務整合性・DB 間参照を検査してから、記録を解除し保全を清掃する。
- [x] 置換・最終検査・記録解除のいずれかで失敗した場合のテストを追加する。全対象が保全時点 (新規作成分は不存在) へ戻ること、巻き戻せない場合は通常起動を禁止し、対象・保全先・手順を表示することを確認する。

C の検証記録 (Windows ローカル): [backup_bundle_recovery.py](../../../src/building_manager_mini/db/backup_bundle_recovery.py) で保全スナップショットから操作 ID 付きの自動保全 ZIP を作成し、復元候補 API で再検査してから組復元を反映する。全登録 DB の保全を取り、共通 DB → 検針 DB の順で置換し、最終検査失敗時は全対象を巻き戻す。利用者確認に従い、共通 DB なし＋検針 v7 と共通 DB＋検針 v1〜v6 の異常状態では ZIP を省略し、成功後も安全保全を残して保全先を含む通知を返す。自動 ZIP 検査失敗時の一時成果物削除と、未公開安全保全の清掃もテストした。全体 `uv run pytest --cov` は 2,205 件成功・1 件スキップ (Windows の `time.tzset()` 非対応)、総合カバレッジ 94%。共通基盤 `db/` のカバレッジは 91%。`uv run ruff check`・`uv run ruff format --check`・`uv run pyright` と配布許可リストを含む対象テストが成功した。

#### D. 共通のバックアップ・復元画面と入口

- [x] 共通のバックアップ・復元画面を `building_manager_mini/ui` に作る。ZIP 作成 (既定ファイル名・保存先の選択・成功時の保存先表示) と、ZIP の選択・候補検査・プレビュー・最終確認・復元を備える。最終確認では、置換する DB・自動保全先・再起動することを明示する。処理中は操作を無効にする。
- [x] 共通入口 (アプリ選択画面) に画面の入口を追加する。開く前に DB 状態判定を行う。新規環境と移行行では、共通設定画面と同じ手順 (共通 DB の作成、②b の初回移行) を経てから開く。異常行では、異常の内容を表示したうえで ZIP 復元だけを有効にし、作成は無効にする。
- [x] 検針の既存入口 (「ファイル」→「バックアップ・復元」) を置き換え、ホストから注入された呼出しで共通画面を開く。検針 UI は共通画面を直接生成しない。未保存編集がある場合は、既存の離脱確認で解決してから開く。
- [x] ②a の暫定 v7 単体バックアップ・復元を廃止する。対象は旧 `src/meter_reading_mini/ui/dialogs/backup_restore_dialog.py`、`src/meter_reading_mini/core/backup_restore_service.py`、`SQLiteBackupRestoreRepository` の単体の作成・置換経路、`runtime.py` の `restore_requested`・`restore_after_shutdown`、`pre-restore_*.db` への保全とする。検査部分は B の検針検査として再利用する。単体置換で検査を迂回できないこと、`.db` を選ぶと 0 のとおり拒否されることをテストする。

D の検証記録 (Windows ローカル): 共通画面を [backup_restore_dialog.py](../../../src/building_manager_mini/ui/backup_restore_dialog.py) に実装し、ZIP 作成・候補検査・プレビュー・最終確認・置換対象／自動保全先／再起動の通知と、処理中の操作無効化を追加した。アプリ選択画面と検針メニューの両方から開け、検針側はホスト注入のコールバックと既存の離脱確認だけを使う。画面表示前に共通 DB の準備・初回移行を行い、異常状態では理由を示して ZIP 作成を無効にし、復元候補検査だけを利用可能にする。`.db` は単体復元未対応として拒否する。旧検針単体復元 UI・Service・Repository 接続を削除し、旧専用テストを共通 ZIP 候補検査と新 UI／ホスト経路のテストへ移した。core Service は DB 実装を直接 import せず、[entrypoint.py](../../../src/building_manager_mini/entrypoint.py) から DB 操作を注入する。README の操作手順・保存先とモジュール一覧も ZIP 経路に更新した。配布許可リストから削除済みファイルを除外し、`test_distribution_build.py` は 30 件成功。対象 84 件と全テスト 2,114 件が成功し、Windows の `time.tzset()` 非対応による 1 件をスキップ、総合カバレッジ 93%。全体 Ruff・format check、Pyright (0 件) も成功した。Windows exe の手動確認と必須 CI は G に残す。復元後にアプリ選択画面を表示する変更と実入口の中断・失敗試験は E・F に残す。

#### E. 復元後の再起動をアプリ選択画面へ変更する

- [x] 復元の実行を、イベントループ終了後の共通ホスト ([host_runner.py](../../../src/building_manager_mini/ui/host_runner.py)) へ移す。登録アプリの終了処理で全接続を閉じてから C の反映手順を実行し、成功時は `restart_application` で共通入口を起動する。再起動通知には自動保全 ZIP のパスを渡す。
- [x] 再起動後は `restart_target` のアプリを自動で開かず、アプリ選択画面を表示してから完了通知 (自動保全先を含む) を表示する。登録契約の `restart_target` と関連処理・テストは削除する。
- [x] 復元失敗・再起動失敗の通知を共通ホストに集約する。通知には現行 DB の状態 (変更なし／巻き戻し済み／復旧待ち) と保全先を含める。異常状態からの復元に成功した後、状態判定が通常起動になることを確認する。
- [x] 既存の復元・再起動テスト ([test_host_runner.py](../../../tests/building_manager_mini/test_host_runner.py)・[test_backup_restore_service.py](../../../tests/building_manager_mini/test_backup_restore_service.py)・[test_restart.py](../../../tests/meter_reading_mini/test_restart.py) 等) を、ZIP とアプリ選択画面を前提に更新・移設する。

E の検証記録 (Windows ローカル): 復元は登録アプリのイベントループ終了後に実行し、復元前に実行時リソースを閉じる。再起動後はアプリ選択画面を表示し、自動保全 ZIP または安全保全先を含む完了通知を表示する。登録契約から `restart_target` とアプリ別の復元・再起動エラー通知を削除し、共通ホストで変更なし・巻き戻し済み・復旧待ちを区別して通知する。イベントループ異常時は復元せず、同じ失敗通知へ集約する。復旧失敗時の中断記録と保全先保持、異常状態から復元後に `READY` 判定となることをテストした。`uv run pytest --cov --cov-report=term:skip-covered -q` は 2,121 件成功・1 件スキップ (Windows の `time.tzset()` 非対応)、総合カバレッジ 94%。Ruff 検査・整形確認と Pyright も成功した。

#### F. 中断・失敗時の実入口試験

- [x] 組復元で子プロセスを強制終了する試験を追加する。終了させる時点は、自動保全 ZIP の確定前、進行中記録の確定直後、共通 DB の置換直後 (1 DB 反映直後)、検針 DB の置換後で最終検査の前、起動時の復旧途中とする。いずれも共通入口から再起動し、両 DB の内容・存在状態・残存 WAL の除去が操作前と一致すること、復旧完了前に業務画面・共通設定画面・バックアップ・復元画面が開かないことを確認する。
- [x] 実入口で次の復元を確認する: ZIP の正常往復 (取得後に両 DB を変更してから復元し、両方が取得時点へ戻ること)、共通 DB のみ ZIP の復元 (新規環境・検針 DB あり環境)、自動保全 ZIP からの復元、異常状態 (共通なし＋v7 等) からの復元。

F の検証記録 (Windows ローカル): [test_backup_bundle_process.py](../../../tests/building_manager_mini/test_backup_bundle_process.py) は、検針登録と共通入口 (`building_manager_mini.__main__`) を子プロセスで実行し、復元画面から候補検査・確定を通している。自動保全 ZIP の確定前・進行中記録の確定直後・共通 DB 置換直後・検針 DB 置換後の強制終了後に共通入口から再起動し、操作前の両 DB 内容と存在状態、関連ファイルの不在を確認した。検針 DB 置換後のケースでは起動時復旧の共通 DB 復元直後にも強制終了し、次の起動で復旧が完了して選択画面だけが開くことを確認した。通常経路では両 DB ZIP の往復と自動保全 ZIP の再復元、新規環境・検針 DB あり環境での共通 DB のみ ZIP 復元、共通 DB 欠損＋v7 からの ZIP 復元を確認した。`uv run pytest tests/building_manager_mini/test_backup_bundle_process.py tests/meter_reading_mini/test_distribution_build.py -q` は 38 件成功、対象 Ruff・整形確認と Pyright (0 件) も成功した。

#### G. 品質ゲート・配布検証・PR

- [x] 層境界テストを維持・更新する (共通基盤 → 検針の import 禁止、検針 `core` → 共通基盤の import 禁止、Qt 非依存・壁時計直呼び出し禁止)。新規モジュールを配布用 spec・`bundle-files.txt`・`source-files.txt`・`scripts/build_windows.py` に追加し、削除したモジュールも除外して、`test_distribution_build.py` を通す。
- [x] [verify_windows_exe.ps1](../../../scripts/verify_windows_exe.ps1) の復元手順を、共通画面での ZIP 作成・復元、アプリ選択画面への再起動、自動保全 ZIP の確認に更新する。
- [x] Ruff の検査・整形確認、Pyright、`uv run pytest --cov`、各カバレッジゲート (共通: `paths.py`・`entrypoint.py`・`launcher.py`・`settings.py`・`core/*`・`db/*`、検針: `core/*`・`db/*`) を確認する。
- [x] Windows exe を新しい出力先へ再ビルドし、一時保存先で手動確認する。確認項目: ZIP の作成 (2 DB・共通 DB のみ)、両入口からの画面表示、復元・アプリ選択画面への再起動・完了通知、自動保全 ZIP からの復元、異常状態からの復元、破損 ZIP と単体 `.db` (v1〜v6・v7) の拒否。
- [x] [README](../../../README.md) のバックアップ・復元の操作説明と保存先を ZIP に合わせて更新する (正本への統合は 3 章の Phase 完了時に行う)。
- [x] 必須 CI (`test (windows-latest)`・`test (ubuntu-latest)`) の成功を確認する。PR の Overview に、廃止した②a の暫定 v7 単体復元と、④への引継ぎ (0 の暫定拒否を旧単体復元の入口へ置き換えること) を明記する。
- [x] 本節と PR 表の状況を更新する。2 章の ②-2 (ZIP 部分)・②-3 の復元後再起動・④ を受入条件と照合し、満たした項目にチェックを入れる。

G の検証記録 (Windows ローカル):

- [層境界テスト](../../../tests/meter_reading_mini/test_contract_boundaries.py) は、共通画面を検針 UI から直接 import せずホスト経由で開くことと、両アプリで時刻ヘルパー以外の壁時計直呼び出しを禁止することを検査する。ZIP 関連モジュールは [spec](../../../packaging/meter_reading_mini.spec) の通常の依存解析で exe 内の PYZ に収録し、[ビルド時の PYZ 検査](../../../scripts/build_windows.py) で新規 7 モジュールの存在と廃止した検針の 4 モジュールの不在を検査する。[物理ファイル許可リスト](../../../packaging/bundle-files.txt) は、ZIP manifest のアプリ版取得に必要な `METADATA` を追加した。アプリの配布メタデータは起動登録と版数取得に必要な 2 ファイルに絞り、開発環境の情報を収録しない。[ソース許可リスト](../../../packaging/source-files.txt) は追加・削除済みソースと一致する。層境界・配布・Windows パッケージングの対象テストは 86 件成功した。
- Ruff の検査・整形確認、Pyright (0 件) は成功した。Windows の既定 Qt 設定で `uv run --locked pytest --cov -q` は 2,132 件成功・1 件スキップ (`time.tzset()` が Windows 非対応)。カバレッジは総合 94%、検針 `core` 96%・`db` 90%、共通 `paths.py` 95%・`entrypoint.py` 98%・`launcher.py` 100%・`settings.py` 95%・`core` 98%・`db` 91% で、各 90% ゲートを満たした。
- 新しい出力先への Windows exe ビルドと、一時保存先での [exe 自動検証](../../../scripts/verify_windows_exe.ps1) は成功した。両入口での復元、2 DB・共通 DB のみの ZIP、アプリ選択画面への再起動と完了通知、自動保全 ZIP からの再復元、共通 DB 欠損時の安全保全、破損 ZIP と v1〜v7 単体 `.db` の拒否を確認した。以前は再起動したプロセスで続けて再復元した試行が途中終了したが、セキュリティソフトに引っかかっていたとの利用者報告後に再実行し、連続復元を含む自動検証が 2 回成功した。途中終了の原因は確定していない。この自動検証を実施した 2026-12-01 時点では、人手による確認は未実施。
- 2 章 ②-2 の ZIP 部分と ②-3 の ZIP 復元後再起動、④-1・④-2、④-3 の ZIP 部分を A〜F のテスト結果と照合した。②-2・②-3 のチェックは旧単体復元の経路も満たした時点とし、④-3 のチェックは ZIP と旧単体の区別表示がそろう④まで保留する。
- PR の Overview への引継ぎ: ②a の暫定 v7 単体復元を廃止した。③では単体 `.db` を拒否しており、④では v1〜v6 に限り、この暫定拒否を照合付きの旧単体復元入口に置き換える。利用者向けリリースは④と Phase 完了確認の後とする。

### PR ④ のタスク

範囲は 2 章の ⑤ (旧検針 DB v1〜v6 の単体復元)、②-1 の旧単体復元経路、④-3 のうち ZIP と旧単体を区別した表示と、③の暫定拒否の置換とする。Phase 2 の最終 PR であり、ブランチは `feature/bm-phase2-legacy-restore` (予定)。各タスクは実装と対象テストの成功を確認してからチェックする。

#### 0. 着手条件と方針

- 着手は③のマージ後とする。③の空き容量確認・自動保全 ZIP・組復元の反映手順・共通のバックアップ・復元画面・アプリ選択画面への再起動と、②b の移行候補作成 (v1〜v6 → v6 一時候補、旧 `staff`・タイムゾーンの読出し、DB 間参照検査) を再利用し、同じ処理を重複して作らない。
- ③の 0 の暫定拒否 (`.db` を「単体復元は未対応」として拒否) を、この PR で旧単体復元の入口に置き換える。
- 対象は v1〜v6 の旧運用 DB・旧版で作成した単体バックアップ・②b の初回移行で作った自動保全 `.db` とする。v7 以上の単体 `.db` は引き続き拒否する。原本は読取専用で開き、識別子を書き足さない。
- 照合・反映のオーケストレーションは `building_manager_mini` に置く。検針固有の処理 (旧 DB の段階移行、旧 `staff` の読出し、v6 → v7、業務検査) は登録契約の拡張点で接続する。検針 `core` は共通基盤を、共通基盤は検針を import しない。
- 操作種別は [recovery.py](../../../src/building_manager_mini/db/recovery.py) の `restore_legacy` を使う。変更前の現行 DB が存在すれば③の自動保全 ZIP を作り、共通 DB を置換しない場合も ZIP に収録する。成功時は③と同じくアプリ選択画面から再起動して完了通知を表示する。
- 担当者の照合 (既存担当者への対応付け・新規追加・改名) は氏名で自動決定しない。プレビューした照合計画だけを確定でき、復元元や計画が変わったら候補を破棄する。

#### A. 旧単体の判別と候補作成 (DB 非公開の処理)

- [x] 選択ファイルを拡張子と内容 (ZIP・SQLite のヘッダ) の両方で判別し、食い違いは拒否する。`.db` は読取専用で開き、SQLite 以外・破損・v1〜v6 以外 (v0、v7 以上、未対応版)・スキーマ不正を理由付きで拒否する。
- [x] ②b の候補作成関数で、一時ディレクトリに v6 候補を作る (backup API での複製 → 段階移行 → 版別・業務整合性検査)。続けて旧 `staff` 全件 (ID・氏名・有効状態・訂正記録からの参照件数) と `app.timezone.v1` (未設定時は `Asia/Tokyo`、不正値は拒否) を読み出す。
- [x] ③の空き容量確認を流用し、一時候補・共通 DB 候補・`safety/` への保全・自動保全 ZIP の見込み合計を事前に確認する。不足時は何も作らずに中止する。
- [x] テストを追加する。v1〜v6 の各版と初回移行の自動保全 `.db` から候補を作れること、v7 以上・非 SQLite・破損・スキーマ不正・タイムゾーン不正・容量不足を拒否すること。いずれの場合も原本 (SHA-256・更新時刻) と現行 DB が変わらず、一時ファイルが残らないこと。

#### B. 照合計画 (系統・担当者・タイムゾーン) を作る

- [x] 照合計画のモデルと検証を `building_manager_mini/core` に、Qt・sqlite3 に依存せず定義する。入力は旧担当者一覧・旧タイムゾーン・現行の系統 UUID (検針 DB の `meter_app_metadata`。未設定と DB 不存在を区別する)・共通担当者一覧・旧 ID 対応表・現行タイムゾーン・業務日依存データの判定結果とする。
- [x] 系統を選ばせる。「同じ系統」を選択肢に出すのは、現行の検針 DB に系統 UUID がある場合だけとする。純粋な新規 v7 DB と検針 DB 不存在では「別系統」だけとし、新しい系統 UUID を発行する。
- [x] 同じ系統では、対応表に一致する旧 ID に現行 UUID を再利用する。旧氏名・有効状態が違っても現行の担当者マスタは変更しない。対応表にない旧 ID と、別系統の場合の全旧 ID を「未解決」とする。
- [x] 未解決の旧担当者ごとに「既存担当者へ対応付け」か「新規追加」の選択を必須にする。同名でも自動選択しない。
- [x] 既存担当者への対応付けは 1 対 1 に限る。同一復元内の別の旧 ID や、同じ系統の対応表で使用済みの担当者への重複を拒否する。
- [x] 新規追加の氏名には共通の検証 (前後空白の除去・必須・一意) を適用し、既存担当者や他の新規追加名と重複する間は改名するまで確定させない。有効状態は旧担当者の状態を引き継ぐ (初回移行と同じ扱い)。
- [x] タイムゾーンを照合する。一致すれば変更しない。不一致の場合は、置換対象の検針 DB を除いて登録アプリの業務日依存データ判定 (②a の拡張点) を行う。依存データがある、または判定できない場合は中止する。どちらでもなければ、候補のタイムゾーンを採用する確認を必須にし、取消は復元全体の取消とする。
- [x] 変更対象を決める。担当者の追加・対応表の追加・タイムゾーンの変更がどれもなければ検針 DB だけ、いずれかがあれば共通 DB と検針 DB とする。
- [x] テストを追加する。対象は⑤の表の各行、同じ系統を選べない条件、1 対 1 違反、重複名 (既存・新規同士・前後空白)、依存データ有無別のタイムゾーンの扱い、変更対象の決定とする。

B の検証記録 (Windows ローカル): [legacy_restore.py](../../../src/building_manager_mini/core/legacy_restore.py) に Qt・sqlite3 非依存の入力モデル、系統選択・担当者照合・タイムゾーン確認・置換対象の検証を実装した。[test_legacy_restore.py](../../../tests/building_manager_mini/test_legacy_restore.py) を追加し、同系統の対応表再利用、別系統での全件照合、1 対 1 制約、氏名重複、タイムゾーン依存状態と置換対象を確認した。`packaging/source-files.txt` に実装・テストを追加し、`test_distribution_build.py` と `test_contract_boundaries.py` を含む対象 70 件が成功、新規モジュールのカバレッジは 93%。対象ファイルの Ruff 検査・整形確認と Pyright も成功した。画面・候補確定・反映・復旧・実入口試験は C〜G の範囲に残す。

#### C. 確定候補の作成と DB 間検査 (DB 非公開の処理)

- [x] 共通 DB を変更する場合は、現行の共通 DB を backup API で一時コピーする。そこへ担当者の追加、対応表の追加 (`source_application = meter-reading`、`source_database_id` = 系統 UUID)、タイムゾーンの変更を 1 トランザクションで適用する。適用には②b の Service / Repository を再利用する。
- [x] v6 候補に [migrate_v6_to_v7](../../../src/meter_reading_mini/db/migrations.py) を、照合計画の系統 UUID と旧 ID→UUID 対応表で適用する。
- [x] 候補を再オープンして検査する (共通 DB を変更しない場合は現行の共通 DB を読取専用で使う)。検査項目は、版別スキーマ、業務整合性 (Decimal 値・状態と値の対応・交換境界)、監査署名、訂正記録の `staff_id` が共通担当者に存在すること、対応表と旧 `staff` 全件の 1 対 1、系統 UUID の一致とする。DB 間参照は②b の検査を再利用する。
- [x] DB を変更しない復元プレビューを返す。内容は旧 DB の版・件数・タイムゾーン、系統の扱い、担当者ごとの照合結果、置換する DB、自動保全の作成有無とする。復元元の再選択・計画の変更・検査失敗では旧プレビューと候補を破棄する。確定時は、プレビューと同じファイル (ファイル識別とハッシュ) と同じ計画であることを再検証する。
- [x] テストを追加する。業務行・`staff_name`・`updated_by`・監査署名が変わらないこと、候補作成・検査の各段階の失敗で現行 DB と原本が変わらず一時ファイルが残らないこと。

C の検証記録 (Windows ローカル): 共通 DB の候補複製・一括適用、v6→v7 候補作成、再オープン後のスキーマ・業務・担当者参照・系統・対応表検査、復元プレビューと確認時の再検証を実装した。`test_initial_migration.py` で同系統／別系統、旧担当者スナップショット、タイムゾーン、現行 DB・原本の不変性、失敗時の一時候補清掃、ソース／計画／現行 DB の変更検出を確認した。業務行・訂正記録の `staff_name` と読取結果の `updated_by`・監査署名の保持は、populated v6 DB を用いる `test_v6_to_v7_migration_preserves_business_data_and_uses_supplied_uuids` で確認した。全体 `uv run --locked pytest --cov -q` は 2,205 件成功・1 件スキップ、総合カバレッジ 93%、検針 `core` 96%・`db` 90%、共通 `core` 94%・`db` 90%。個別ゲートは `paths.py` 95%・`entrypoint.py` 98%・`launcher.py` 100%・`settings.py` 95%。Ruff 検査・整形確認と Pyright (0 件) も成功した。

#### D. 反映と復旧基盤への接続

- [x] 反映手順を③の組復元と共通化する。手順は次のとおり。
  1. 全体ロック下で未保存編集を解決し、全登録アプリを終了して全接続を閉じる。
  2. 候補と照合計画を再検証する。
  3. `prepare_operation` (`restore_legacy`。対象は B で決めた DB) を実行する。自動保全 ZIP には存在する現行 DB をすべて収録する。続けて `mark_operation_applying` で進行中にする。
  4. 共通 DB → 検針 DB の順に、チェックポイントと副ファイルの除去を確認してから置換する。不存在だった DB は新規に公開する。
  5. `complete_operation` で版・業務整合性・DB 間参照を検査してから記録を解除し、保全を清掃する。
  6. アプリ選択画面から再起動し、完了通知 (自動保全先・系統の扱い・追加した担当者数) を表示する。
- [x] `restore_legacy` の記録の検査・巻き戻し・取消拒否のテストを、検針 DB のみの変更と 2 DB の変更の両方で追加する。
- [x] 置換・最終検査・記録解除のいずれかで失敗した場合、追加した担当者・対応表・タイムゾーンを含めて全対象を保全時点へ戻すことを確認する。巻き戻せない場合は通常起動を禁止し、対象・保全先・手順を表示する。
- [x] 異常状態 (DB 状態判定表の異常行) からの旧単体復元の可否を決め、利用者確認のうえ 2 章 ⑤ に追記してから実装する。2026-12-01 利用者確認により「共通 DB あり＋検針 DB なし＋旧保存先あり」のみ、旧保存先 DB を復元元に指定した場合に許可する。他の異常行は拒否し、状態判定とテストを追加した。
- [x] ②b からの引継ぎを確認する。初回移行で作った自動保全 `.db` をこの経路で復元できること。移行後に業務を進めてから同じ系統で復元すると、対応表が再利用されて担当者が増えないこと。

D の検証記録 (Windows ローカル): 旧復元セッションを共通ホストの反映経路へ接続し、適用直前の候補・照合計画再検証、登録 DB の照合、自動保全 ZIP 作成、中断記録、共通 DB → 検針 DB の順の置換、最終 DB 間検査、失敗時の全対象巻き戻しを実装した。共通 DB を置換しない場合も自動保全 ZIP に現行共通 DB を含める。再起動通知には系統の扱いと追加担当者数を引き継ぎ、アプリ選択画面で表示する。初回移行の自動保全 `.db` を同じ系統で復元し、業務後に追加した担当者を保持しながら旧 ID 対応表を再利用し、担当者が増えないことを確認した。別系統復元の最終検査失敗では、新規担当者・対応表・タイムゾーンを含む共通 DB と検針 DB が操作前へ戻ることを確認し、復旧検査も失敗する場合は中断記録・安全保全を残して `recovery_pending` とし、再試行で復旧できることを確認した。対象テスト・Ruff・format check・Pyright は成功。E〜G の画面組込み・実入口中断試験・配布検証は引き続き未完了。

#### E. 共通のバックアップ・復元画面への組込み

- [x] ③の暫定拒否を置き換え、ZIP と旧単体 `.db` を区別して表示する。v7 以上の単体は「単体復元の対象外 (ZIP を使用)」として拒否する。
- [x] 照合の画面を作る。順序は、系統の選択 → 担当者の対応表 → タイムゾーンの採用確認 → 最終確認 とする。
  - 担当者の対応表には旧 ID・旧氏名・有効状態・参照件数・照合結果を表示する。再利用は表示のみとし、未解決の行では既存担当者の選択、または新規追加と氏名の編集を行う。
  - 担当者の選択欄は氏名だけを表示し、UUID は詳細に表示する。
  - 最終確認では、置換する DB・自動保全先・再起動することを明示する。
- [x] 未解決・重複名・1 対 1 違反が残る間は確定を無効にし、理由を行ごとに表示する。取消・照合不能では共通 DB・検針 DB とも変更せずに理由を表示する。復元元や計画を変えたら旧プレビューを破棄する。
- [x] UI テストを追加する。対象は、区別表示と v7 単体の拒否、確定ボタンの有効・無効の条件、取消時に DB が変わらないこと、異常状態での入口の扱い (D の決定に従う) とする。

E の検証記録 (Windows ローカル): 共通復元画面から ZIP 復元と旧 `.db` 照合ウィザードを分岐し、系統・担当者・タイムゾーン・最終確認の順に接続した。担当者の未選択・重複名・1 対 1 違反は行単位で理由を表示し、無効中は次へ進めず、戻る・取消では候補を破棄する。旧単体 v7 以上は ZIP を使うよう拒否する。担当者候補は UUID を選択欄に出さず、詳細ツールチップで確認できる。対象 UI テストと既存の異常状態テストを含め `uv run pytest --cov -q` は 2,218 件成功・1 件スキップ、`entrypoint.py` カバレッジ 95%。Ruff と Pyright も成功。F の実入口中断試験と G の配布検証・README 更新等の残務は別途継続する。

#### F. 中断・失敗時の実入口試験

- [x] 担当者の追加を伴う旧単体復元で、子プロセスを強制終了する試験を追加する。終了させる時点は、自動保全 ZIP の確定前、進行中記録の確定直後、共通 DB の置換直後 (1 DB 反映直後)、検針 DB の置換後で最終検査の前、起動時の復旧途中とする。いずれも共通入口から再起動し、両 DB の内容・存在状態・残存 WAL の除去・担当者・対応表・タイムゾーンが操作前と一致すること、復旧完了前に業務画面・共通設定画面・バックアップ・復元画面が開かないことを確認する。
- [x] 実入口で次の復元を確認する: 同じ系統 (対応表の再利用で担当者が増えない)、別系統 (新規環境・純粋な新規 v7 DB)、既存担当者への対応付けと新規追加の混在、タイムゾーンの採用、検針 DB のみの置換、初回移行の自動保全 `.db`。拒否 (v7 単体・破損・照合の取消・依存データありでのタイムゾーン不一致) では変更前の内容が保たれることを確認する。

F の検証記録 (Windows ローカル): [test_backup_bundle_process.py](../../../tests/building_manager_mini/test_backup_bundle_process.py) を旧単体復元にも拡張し、共通入口を使う子プロセスで担当者追加・タイムゾーン変更を含む強制終了試験を実装した。自動保全 ZIP 確定前、進行中記録確定直後、共通 DB 置換直後、検針 DB 置換後、起動時復旧中断の各ケースで再起動後に両 DB の内容・存在状態、担当者・対応表・タイムゾーン、関連 sidecar の除去を確認し、復旧中は QApplication も生成されないことを確認した。実入口では同系統、既存 v7／純新規 v7 環境からの別系統、既存担当者への対応付けと新規追加の混在、タイムゾーン採用、検針 DB のみ置換、初回移行の自動保全 `.db` を検証した。v7 単体・破損 DB・照合取消・別アプリに業務日依存データがある場合のタイムゾーン不一致は DB を変更せず拒否することを確認した。試験で判明した空の SQLite WAL sidecar による誤ったプレビュー無効化を修正し、純新規 v7 に系統 UUID がない状態を旧単体復元で正しく扱うよう修正した。`uv run --locked pytest tests/building_manager_mini/test_backup_bundle_process.py tests/meter_reading_mini/test_initial_migration.py -q` は 83 件成功。対象 Ruff 検査・整形確認と `uv run --locked pyright` (0 件)、`git diff --check` も成功した。

#### G. 品質ゲート・配布検証・PR

- [x] 層境界テストを維持・更新する (共通基盤 → 検針の import 禁止、検針 `core` → 共通基盤の import 禁止、Qt 非依存・壁時計直呼び出し禁止)。新規モジュールを配布用 spec・`bundle-files.txt`・`source-files.txt`・`scripts/build_windows.py` に追加し、`test_distribution_build.py` を通す。
- [x] [verify_windows_exe.ps1](../../../scripts/verify_windows_exe.ps1) に、旧 v6 単体の復元 (別系統・担当者の新規追加) と v7 単体の拒否を追加する。
- [x] Ruff の検査・整形確認、Pyright、`uv run pytest --cov`、各カバレッジゲート (共通: `paths.py`・`entrypoint.py`・`launcher.py`・`settings.py`・`core/*`・`db/*`、検針: `core/*`・`db/*`) を確認する。
- [x] Windows exe を新しい出力先へ再ビルドし、一時保存先で手動確認する。確認項目: 旧 v1〜v6 単体 (旧運用 DB・旧単体バックアップ・初回移行の自動保全 `.db`) の復元 (同じ系統・別系統)、担当者の対応付け・新規追加・改名要求、タイムゾーンの採用と拒否、アプリ選択画面への再起動と完了通知、v7 単体の拒否、原本が変わらないこと。
- [x] [README](../../../README.md) のバックアップ・復元の説明に旧単体復元の操作を追加する (正本への統合は 3 章の Phase 完了時に行う)。
- [x] 必須 CI (`test (windows-latest)`・`test (ubuntu-latest)`) の成功を確認する。PR の Overview に、置き換えた③の暫定拒否と、Phase 2 の最終 PR であること (利用者向けリリースは 3 章の完了確認後) を明記する。
- [x] 本節と PR 表の状況を更新する。2 章の ②-1 (旧単体復元経路)・④-3 (旧単体の区別表示)・⑤ を受入条件と照合し、満たした項目にチェックを入れたうえで、3 章の完了確認へ進む。

G の検証記録 (Windows ローカル):

- 旧単体の照合モデルの Qt・sqlite3 非依存と検針 UI のホスト経由呼出しを [層境界テスト](../../../tests/meter_reading_mini/test_contract_boundaries.py) に追加し、既存の import・壁時計の制約も確認した。旧単体復元の `core`・`db` の新規モジュールは [spec](../../../packaging/meter_reading_mini.spec) の通常 import から PYZ に収録し、[ビルド検査](../../../scripts/build_windows.py) で欠落を拒否する。両モジュールとテストは既に [ソース許可リスト](../../../packaging/source-files.txt) にあり、[物理ファイル許可リスト](../../../packaging/bundle-files.txt) には `.py` を追加しない。層境界と配布関連 (`test_distribution_build.py` を含む) の対象テスト 89 件が成功した。
- exe 操作で、「新規追加」時に氏名欄が有効にならない問題と、確定後の終了処理でホストへ引き渡す候補が破棄される問題を発見した。[復元画面](../../../src/building_manager_mini/ui/backup_restore_dialog.py) を修正し、[UI テスト](../../../tests/building_manager_mini/test_backup_restore_dialog.py) に再発防止の検査を追加した。
- 最終変更で Ruff の検査・整形確認と Pyright (0 件) が成功した。Windows の既定 Qt 設定で `uv run --locked pytest --cov` は 2,237 件成功・1 件スキップ (`time.tzset()` が Windows 非対応)。行カバレッジの表示値は総合 93%、検針 `core` 96%・`db` 90%、共通 `paths.py` 95%・`entrypoint.py` 95%・`launcher.py` 100%・`settings.py` 95%・`core` 94%・`db` 90% で、各 90% ゲートを満たした。
- 新しい出力先へ Windows exe を再ビルドし、追加した検証を個別に実行した。旧 v6 単体を別系統で復元し、担当者 2 名の新規追加と旧 ID 対応表、タイムゾーン採用、原本の SHA-256・更新時刻の不変、共通 DB の自動保全 ZIP、アプリ選択画面への再起動と完了通知を確認した。v7 単体は ZIP を案内して拒否し、確定が無効であることを確認した。当初、全体の exe 自動検証は連続 ZIP 復元の 2 回目で中断したが、アンチウイルスソフトが停止させていたとの利用者報告を受け、停止後に再実行した。検証スクリプトの破損 ZIP 拒否の期待メッセージを現行文言 (`拡張子は ZIP ですが、ZIP ヘッダーがありません。`) に合わせ、担当者セルの位置確定待ちとフォーカス判定を修正した。コミット `fd791ee` の内容から新しい出力先へ exe を再ビルドし、`verify_windows_exe.ps1` の全体が終了コード 0 で成功した (2026-12-01 20:25〜20:26)。連続 ZIP 復元・自動保全 ZIP の再復元、旧 v6 単体復元、v7 単体・破損 ZIP 拒否、共通 DB のみの復元、異常状態の安全保全、シートの Chromium 検証、集計・PNG、二重起動拒否、タイムゾーン、新規 DB 作成、早期起動エラー通知を確認した。これは自動操作の結果であり、人手による確認とは区別する。
- 2 章の ②-1・④-3・⑤ を先行 PR と A〜G の検証結果に照合した。PR #87 の Overview を更新し、③の単体 DB 暫定拒否を v1〜v6 の照合復元に置き換え、v7 以降は引き続き ZIP 必須であること、Phase 2 の最終 PR であることを記録した。PR #87 の必須 CI は Windows・Ubuntu とも成功した ([CI run 46755841459](https://github.com/sho-kawasaki-dd/meter-reading-app-mini/actions/runs/46755841459))。利用者から人手による exe 起動確認の完了報告を受けた (2026-12-02)。3 章の完了条件を照合し、本計画を完了として凍結する。

## 2. 実施順と受入条件

### ① 対象 DB と移行候補を定義する

進捗と検証記録は「[進捗と検証記録](#進捗と検証記録-2026-12-02-完了時点)」を参照する。以下の各項目は受入条件であり、複数 PR にまたがるものは全 PR で満たした時点でチェックする。

- [x] [保存先](../../../src/building_manager_mini/paths.py) に `common/common.db`、`backups/safety/<操作ID>/`、`recovery/pending.json` の位置を集約する。全体ロック・ログ初期化・中断復旧・`ApplicationHostWindow`・共通設定画面・一括バックアップ／復元・復元後再起動のオーケストレーションを `building_manager_mini` 側へ引き上げ、検針アプリはアプリ登録契約 (`pyproject.toml` の entry point・`packaging/meter_reading_mini.spec`・`scripts/build_windows.py` を追随) で接続する。対象 DB の識別名・候補検査・業務整合性検査・業務日依存データ判定は登録制とし、共通基盤は検針の Repository や UI を import しない。`ui_settings.json`・ログ・ロック・旧バックアップは組に含めない。
- [x] 共通 DB 初版に UUID 主キーの担当者 (一意な氏名・有効状態・任意の差出人)、旧 ID 対応表、業務タイムゾーンを設ける。対応表は `(取得元アプリ, 取得元 DB の UUID, 旧整数 ID)` を一意にし、共通担当者への外部キーを検査する。差出人は前後空白を除去し、空欄または 254 文字以下で `@` が 1 つの ASCII アドレスに限る (大文字・小文字は正規化せず保持)。ローカル部は 1〜64 文字とし、ローカル部・ドメインとも先頭・末尾・連続する `.` を拒否する。ドメインには `.` を含め、空白・制御文字・`, ; < > " ' ( ) [ ] \` を含む値、表示名形式、日本語ドメインは拒否する。同一アドレスの複数担当者への登録は許可する。DB ごとにスキーマ版を独立管理する。
- [x] 共通 DB の DDL と版別検査定義を作り、配布用 spec・`bundle-files.txt`・`source-files.txt`・ビルド・exe 検証にも追加する。収録一覧と実パッケージの一致をテストする。また `building_manager_mini/core`・`db` の層境界検査 (`ui → core → db`・Qt 非依存・壁時計直呼び出し禁止) と CI の 90% カバレッジゲート (`settings.py`・`core/*`・`db/*`) を追加する。
- [x] 検針の [v6 スキーマ](../../../src/meter_reading_mini/db/schema_v6.sql) を凍結し、[移行・版別検査](../../../src/meter_reading_mini/db/migrations.py) に v7 を追加する。新規作成と段階移行の到達スキーマを一致させる。検針 DB v7 の系統 UUID は専用 1 行メタ表 `meter_app_metadata(singleton=1, source_series_id)` に保持し、純粋な新規 v7 DB では行を作らず、v6 以前からの初回移行または旧単体復元時にのみ記録する。DB 上の UUID 化対象列は `assignment_calculation_corrections.staff_id` (`TEXT NOT NULL` + UUID 形式検査) とする。v6 → v7 移行は系統 UUID と旧 ID→UUID 対応表を外部注入する専用手順とし、既存の単体 `open_database()` による v6 以前の自動 `pre-migrate` 移行は無効化する。旧担当者表とタイムゾーン設定を現行マスタとして残さず、`meter_app_settings` から `app.timezone.v1` を削除し、`bootstrap_default_settings` の初期投入対象からも外す。`db/restore.py` の旧 `staff` 件数参照を置換する。配布用 spec・DDL 収録一覧・ビルド・exe 検証にも新旧スキーマを反映する。
- [x] 初回移行は一時候補で全担当者 (無効者を含む) と全参照を照合する。新規環境では旧担当者ごとに UUID を割り当て、氏名・有効状態を保って共通 DB へ登録し、対応表を作る。氏名で統合せず、記録時の `staff_name`・`updated_by`、検針結果・監査署名は書き換えない。タイムゾーンは旧設定を継承し、未設定時だけ `Asia/Tokyo` とする。不正な設定や参照切れは移行失敗として通知する。
- [x] 検針 `core` は自身の `StaffRepository` Protocol を維持して `building_manager_mini` への依存を増やさず (`test_contract_boundaries.py` の境界を維持)、[app_context.py](../../../src/meter_reading_mini/app_context.py) の組み立て層で共通 DB の読取専用接続 (`mode=ro` / `PRAGMA query_only = ON`) を使う Repository 実装を注入する。担当者・タイムゾーンの共通 Service / Repository は共通基盤へ置き、検針側の担当者マスタ画面・更新処理は共通設定への案内に置き換える。検針 Service は業務操作で共通 DB に書き込まない。

### ② 中断しても戻せる反映処理を先に作る

- [x] 初回移行・組復元・旧単体復元で同じ保全手順を使う。全体ロック下で未保存編集を解決し、書込みを止め、使用中のすべての接続 (共通 DB の読取・書込両接続と検針 DB) を閉じる。候補を検査した後、変更対象すべての現行 DB を SQLite の backup API で `backups/safety/<操作ID>/` に保全・検査し、保全先の SHA-256 とサイズを記録する。元々存在しない DB は「不存在」と記録する。旧 DB からの初回複製では原本を残すため、原本を保全対象にしない。
- [x] 変更前の現行 DB が 1 つ以上存在する場合、**置換より前** (保全・検証の直後) に `backups/safety/<操作ID>/` から `format_version: 1` の自動保全 ZIP を `.partial` 経由・`os.replace` で `backups/` に確定し、利用者用 ZIP と同じ検査・復元経路で復元可能にする。検針 DB のみを変更する場合も、存在する共通 DB を ZIP 用に保全して収録する (共通 DB は置換対象に含めない)。例外として共通 DB がなく現行の旧 v1〜v6 検針 DB が存在する初回移行では、旧検針 DB を単体で自動保全し、旧単体の照合復元経路で復元できるようにする。利用者確認 (2026-12-01) により、共通 DB がなく検針 v7 のみがある異常状態、および共通 DB と検針 v1〜v6 が併存する異常状態では自動保全 ZIP を作成しない。これらの操作でも安全保全と中断記録を作成し、成功後も `backups/safety/<操作ID>/` に操作前 DB を保持して次の内容を通知する: 「自動保全 ZIP は作成できません。操作前の DB は安全保全先に保持しました。復元可能な一式が必要な場合は、状態を確認してから操作してください。」変更前の現行 DB がすべて不存在の操作 (旧 DB からの初回複製・純新規作成) では自動保全を作成しない。v7 以降の検針単体 DB は復元対象にしない。
- [x] **最初の現行 DB への書込み・置換より前**に、`recovery/pending.json` を一時ファイルへ書き、`fsync` 後に `os.replace` で確定する。記録には操作 ID・種別・段階・自動保全先 (ZIP または例外の旧検針単体 DB) と、対象ごとのパス・元の存在状態・保全先・SHA-256・サイズを含める。WAL の複数 DB コミットを原子操作とみなさない。置換前に現行 DB のチェックポイントおよび `-wal`・`-shm`・`-journal` の除去を確認し、旧 WAL を新 DB に適用しない。全対象の反映後、再オープンして版・業務整合性・DB 間参照を検査してから `pending.json` を解除し `backups/safety/<操作ID>/` を清掃する。復元成功時は共通入口 (アプリ選択画面) から再起動して完了通知を表示する (初回移行成功時は起動を継続)。
- [x] 失敗時は反映済みのものだけでなく**全対象**を保全時点へ戻す。新規作成だった対象は不存在に戻す。書き戻し前に各対象 DB の残存 `-wal`・`-shm`・`-journal` を必ず除去し、保全先の SHA-256 を再検査してから置換する。次回起動は「保存先検証 → 全体ロック → ログ → 中断記録の確認・復旧 → 通常の DB 準備・画面表示」の順とし、復旧中に再中断しても再試行できるようにする。元の状態を再検査するまで記録・保全を残し、復旧不能なら通常起動を禁止して対象・保全先・手順を表示する。

### ③ 初回起動と共通設定に接続する

- [x] 起動時の DB 状態判定を次の表で統一し、存在確認失敗や移行済み DB の片側欠損を新規導入とみなさない。

| `common.db` | 新ルート `meter_reading.db` | 旧保存先 `meter_reading.db` | 扱い                                                                                                                                                 |
| ----------- | --------------------------- | --------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------- |
| なし        | なし                        | なし                        | 新規環境。共通設定を開いた時は共通 DB のみ作成し、検針 DB は検針選択時に v7 で作成 (系統 UUID 未設定)。                                              |
| なし        | なし                        | あり (v1〜v6)               | 初回複製＋移行。検針選択時または共通設定を開いた時の早い方で旧ロック取得 → 非破壊複製 → v7 移行＋共通 DB 作成。確認・通知を行う。                    |
| なし        | あり (v1〜v6)               | 不問                        | Phase 1 からの初回移行。検針選択時または共通設定を開いた時の早い方で②の保全・旧検針単体 DB の自動保全付きで v7 移行＋共通 DB 作成。                  |
| なし        | あり (v7)                   | 不問                        | 片側欠損 (異常)。新規作成せずエラーと復旧手順を表示して中止。旧単体復元も拒否する。                                                                  |
| あり        | なし                        | なし                        | `staff_legacy_id_map` に `meter-reading` の移行記録があれば片側欠損 (異常) として中止。記録がなければ正常な新規環境として検針選択時に v7 DB を作成。 |
| あり        | なし                        | あり                        | 移行状態の不整合 (異常)。自動複製・新規作成せず、旧保存先 DB に限り旧単体復元を案内する。                                                            |
| あり        | あり (v1〜v6)               | 不問                        | 未移行不整合 (異常)。自動移行せずエラーを表示して中止。旧単体復元も拒否する。                                                                        |
| あり        | あり (v7)                   | 不問                        | 通常起動。再起動で UUID や対応表が増えないことを保証する。                                                                                           |

旧単体復元の異常状態に関する利用者確認 (2026-12-01): 「共通 DB あり＋検針 DB なし＋旧保存先 DB あり」だけ、旧保存先 DB を復元元に指定した場合に旧単体復元を許可する。「共通 DB なし＋検針 v7」「共通 DB あり＋検針 v1〜v6」など、ほかの異常状態では拒否する。

- [x] 初期化／移行の完了まで編集を許可せず、旧 DB の探索条件・ロック・非破壊の複製は Phase 1 の契約を維持する。
- [x] 共通設定画面を共通入口と検針の既存入口 (マスタ管理の担当者タブ、設定ダイアログの業務タイムゾーン欄) から開けるようにする。担当者の追加・改名・有効化／無効化・差出人の編集は共通 DB だけに保存し、保存完了時は開いている検針画面 (担当者コンボ・タイムゾーン表示等) へ即時再読込を通知する。氏名は一意に保ち、選択欄 (`StaffComboBox` 等) は氏名のみ表示 (旧 `[ID: ...]` 表記を削除)、マスタ詳細にはコピー可能な UUID を表示する。過去記録の表示名は変えず、無効者は新規記録の選択肢に出さない。
- [x] 検針の担当者参照と保存直前検査を共通 DB へ切り替える。直接入力・スマホ取込確定・計算設定の訂正・交換登録・交換履歴の編集・直前選択の記憶まで UUID を一貫して扱い、整数変換を残さない。担当者の編集画面は共通設定へ案内する。
- [x] 検針の予定生成・締め・集計・画面表示を共通の業務タイムゾーン参照へ接続する。Repository / Service には提供関数で注入し、業務操作の開始時に読んだ値をその操作中は固定する。検針 DB では `planned_readings`・`reading_transactions`・`measurement_definitions`・`meter_assignments`・`replacement_events`・`replacement_boundaries`・`aggregation_formula_versions` のいずれかに行がある、または `reading_cycle_schedule_defaults`・`reading_session_release_offsets` に初期既定 (`0001-01-01`) 以外の行がある場合に「依存データあり」と判定する。登録アプリのいずれかに依存データがあれば変更を拒否する。未作成以外の検査不能・未移行は変更拒否とし、DB がない場合だけ「データなし」と判定する。通常の業務操作は検針 DB のみ、共通設定編集は共通 DB のみを書き込む。

### ④ ZIP の作成・復元を提供する

- [x] 共通の [バックアップ・復元 Service](../../../src/building_manager_mini/core/backup_restore_service.py) と検針 [候補検査登録](../../../src/meter_reading_mini/runtime.py) を再利用する。全体ロックと処理中の書込み禁止により対象 DB の取得間で業務・設定を変更できないようにし、各 DB を `sqlite3.Connection.backup()` で取得する。利用者用 ZIP は共通設定 DB を必須とし、検針 DB が作成済みなら 2 DB、未作成なら共通設定 DB のみを収録する (`format_version: 1`)。ZIP は `manifest.json` と対象 DB のみを収録する。manifest は形式名・`format_version: 1`・種別 (利用者用／自動保全)・作成時刻 UTC・アプリ版・各 DB の識別名・ZIP 内パス・スキーマ版・SHA-256・サイズを記録する。完成した ZIP を再検査してから `.partial` から `os.replace` で確定し、失敗時は不完全な ZIP を成功扱いにしない。
- [x] ZIP の一覧と実体を照合する。`common` 欠落・重複・未知の DB、規定外パス・絶対パス・`..`・ディレクトリ項目、manifest 外のファイル、ハッシュ不一致・サイズ不一致・未対応版は拒否する。展開データは manifest のサイズを上限とし、空き容量は一時展開＋`safety/` 保全＋自動保全 ZIP の見込み合計に安全マージンを加えて `shutil.disk_usage` (テスト時に注入可能) で事前確認する。読取専用検査 → 一時コピーの移行 → 各 DB の業務検査 (数値・状態・交換境界を含む) → 共通担当者参照・タイムゾーンの全件照合 → 対象と保全先の確認 → ②による保全・置換の順を守る。ZIP に含まれない現行 DB (例: 共通 DB のみ ZIP を検針 DB あり環境へ復元) が存在する場合はその DB を置換せず、現行 DB との担当者参照・タイムゾーン整合を置換前に検査して不整合なら拒否する。候補検査・取消では現行 DB を変更しない。
- [x] 共通のバックアップ・復元画面で、ZIP と旧 v1〜v6 検針単体の復元を区別して表示する。v7 以降の単体ファイルは拒否する。検針の既存入口から単体置換で検査を迂回できないようにし、復元成功後は保持中の Service・接続を使い回さず共通入口 (アプリ選択画面) から再起動する。復元後の検針画面自動表示からアプリ選択画面への変更は③で行い、完了通知とあわせて検証する。DB 状態判定表の異常行では原則として ZIP 復元だけを実行できる。このとき業務画面・共通設定画面・ZIP 作成は開かない (2026-12-01 利用者確認)。ただし④で利用者が確認した「共通 DB あり＋検針 DB なし＋旧保存先あり」に限り、旧保存先 DB を指定した旧単体復元を許可する。

### ⑤ 旧検針 DB (v1〜v6) の復元を検証する

旧運用 DB と旧単体バックアップを対象とする。原本に識別子を書き足さず、読取専用検査・一時コピーでの段階移行後に次の規則を適用する。旧 DB の `meter_app_settings` に `app.timezone.v1` が未設定の場合は `Asia/Tokyo` とみなして比較する。

| 候補の状態                             | 確認と反映                                                                                                                                                                                                                                                                                                                                                                                                                |
| -------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 系統の選択                             | 現行と同じ系統を選べるのは、現行の検針 DB に移行元系統 UUID がある場合だけとする (純粋な新規 v7 DB では選択不可)。それ以外は「別系統として扱う」を選び、新しい系統 UUID を発行する。旧原本には識別子を書き足さない。                                                                                                                                                                                                      |
| 同じ系統で対応表に一致する旧 ID がある | 対応する現行 UUID を再利用する。旧氏名・有効状態が異なっても、現在の担当者マスタを巻き戻さない。                                                                                                                                                                                                                                                                                                                          |
| 対応表にない旧 ID がある               | `assignment_calculation_corrections` から未参照の担当者・無効者を含め旧 `staff` 全件を対象とし、担当者ごとに既存の共通担当者への明示的な対応付け、または新規追加を選ぶ。同名候補を自動統合しない。既存共通担当者への対応付けは **1 対 1 のみ** とし、複数の旧 ID を同一既存担当者へ統合することを禁止する。新規追加の氏名が既存担当者または同一復元内の他の新規追加名と重複する場合は、利用者が改名するまで確定できない。 |
| タイムゾーン不一致                     | 置換対象の検針 DB 以外に、いずれかの登録アプリで業務日・時刻依存データがある場合は中止する。ほかに該当データがない場合だけ、候補のタイムゾーンを共通設定へ採用する確認を表示する。採用時は共通 DB も変更対象として保全・反映する。                                                                                                                                                                                        |
| 照合不能、確認取消                     | 共通・検針 DB とも変更しない。理由を表示する。                                                                                                                                                                                                                                                                                                                                                                            |

- [x] 候補の検針 DB に記録する系統 UUID は、同じ系統の確認時は現行 UUID、別系統扱いでは新しい UUID とする。担当者追加・対応表追加・タイムゾーン変更のいずれもない場合は検針 DB だけを置換する。それ以外は変更対象 DB すべてを保全し、共通 DB の変更 → 検針 DB の置換の順とする。参照・履歴・署名を検査し、途中失敗時は追加・変更した担当者、対応表、タイムゾーンも含めて②で戻す。

## 3. 完了確認と引継ぎ

- [x] `tmp_path` のファイル DB と隔離した `BUILDING_MANAGER_MINI_DATA_DIR` で、新規・v1〜v6 の移行／旧単体復元・再実行・片側欠損判定を検証する。新規環境で別系統の旧単体を復元できること (同じ系統が選べないこと)、対応表の再利用・既存担当者への 1 対 1 対応付け・複数旧 ID 統合の拒否・新規追加・重複名 (既存および新規同士) の改名要求を確認する。旧 DB と旧バックアップの不変、移行前後の業務行・監査署名・UUID 対応、改名・無効化後の表示と選択 (`StaffComboBox` に UUID が出ないこと)、設定変更制限を照合する。
- [x] ZIP の正常往復は、取得後に両 DB を変更してから復元し、両方が取得時点へ戻ることを確認する。検針 DB 未作成の新規環境での共通 DB のみ ZIP の作成・復元と、検針 DB あり環境への共通 DB のみ ZIP 復元時の整合検査・不整合拒否も検証する。自動保全 ZIP も同じ復元経路で扱えることを確認する。破損 ZIP、別組の DB 混入、担当者参照切れ、空き容量不足、検査・保全失敗、旧単体の照合拒否では変更前の内容を保持する。
- [x] 子プロセスを、自動保全 (ZIP または例外の旧単体 DB) 確定前、進行中記録確定直後、1 DB 反映直後、最終検査前、復旧途中で強制終了させる。初回移行・組復元・担当者追加を伴う旧単体復元の各経路で実入口から再起動し、両 DB の内容・存在状態・残存 WAL 除去が操作前と一致し、復旧完了前には業務画面が開かないことを確認する。保全の破損時は通常起動せず記録が残ることも検証する。
- [x] 対象テストから始め、Ruff 検査・整形確認、Pyright、`uv run pytest --cov`、共通 (`paths.py`・`entrypoint.py`・`launcher.py`・`settings.py`・`core/*`・`db/*`)・検針 (`core/*`・`db/*`) の各カバレッジ 90% と既存 CI ゲートを確認する。一時ルートで共通設定の両入口、保存後の即時反映、移行通知、ZIP 保存、旧単体の照合・取消、復元後の共通入口への再起動を通して操作し、Windows / Ubuntu 必須 CI の結果と手動確認を区別して記録する。
- [x] 実装 PR は `feature/bm-phase2-<内容>` から次の 5 本に分割して作成する: ①共通 DB・復旧基盤・起動ホスト引き上げと CI ゲート拡張、②a 検針 v7 スキーマ・共通 DB 接続切替 (担当者・タイムゾーン)、②b 初回移行・旧保存先複製接続、③ZIP 作成・復元、④旧検針 DB (v1〜v6) 単体復元。各 PR で `packaging/source-files.txt` 等の配布許可リストを同期し、`test_distribution_build.py` と必須 CI 成功を確認する。④を含む最終 PR より前に利用者向けのリリースを行わない。①の基盤 PR は既存入口を壊さず、後続機能を未接続の状態で安全に起動できることを受け入れ条件にする。
- [x] 完了時に [README](../../../README.md) と正本 3・8 章へ操作・復旧手順を反映する。Phase 3 に **Phase 2 の 2 DB ZIP (および共通 DB のみ ZIP) の復元互換性**を引き継ぐ。未収録の現行 DB は置換せず、現行日誌との担当者・タイムゾーン不整合は置換前に拒否し、検針の写しとの差は拒否理由にしない。実装・検証後にのみ本計画を `implemented/` へ移し、リンクを更新する。
