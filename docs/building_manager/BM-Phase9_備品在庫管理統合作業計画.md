# BM-Phase 9 備品在庫管理 統合作業計画

- 作成日: 2026-12-11
- 状態: 棚卸し・移送計画の作成済み（レビュー指摘反映済み）。実装未着手
- 移送元: `inventory-management-app/`
- 移送元基準: `a71e6a67a77d` (`v0.4.1`、`main`、作業ツリー clean)
- 移送先: `meter-reading-app-mini/`
- 移送先基準: `1e27ab748a94` (`feature/bm-phase7-identity-icons`)
- 移送先の注意: 2026-12-11 の棚卸し時点で、移送先には 18 変更・5 削除・3 未追跡ファイルがある。配布基盤とホスト画面の作業中であるため、これらを上書き・巻き戻し・コミットせず、BM-Phase 7 の作業を確定または分離してから本計画を開始する。
- 前提: [業務日誌アプリ要件定義](業務日誌アプリ要件定義.md) にある「備品在庫管理アプリを同じ共通基盤へ統合する」方針、および [ApplicationRegistration](../../src/building_manager_mini/core/application_contracts.py) の拡張契約を使用する。

## 1. 目的

独立している `inventory-management-app` のソース、テスト、文書、配布に必要な資産を、まず `meter-reading-app-mini` の統合リポジトリ内へ安全に移し、その後に `building-manager-mini` の登録アプリとして動作させる。

この計画の最初の対象は「資産を移すこと」である。運用中の在庫 DB を移した後、担当者・クライアントも初回移行時に共通 DB へ移す。検針・業務日誌への業務データ連携、画面デザインの共通化は後続フェーズに分ける。

### 1.1 今回行うこと

| 区分 | 内容 |
| --- | --- |
| 資産移送 | Python、SQL、テスト、スマホ棚卸資産、在庫文書、在庫固有アイコンを統合リポジトリへ配置する。 |
| 単体互換 | 移送直後も `inventory_manager_mini` パッケージとして単体起動・単体テストができるようにする。 |
| ホスト登録 | `ApplicationRegistration` を実装し、アプリ選択画面から「在庫」を開く。 |
| 保存先移行 | 旧 `%APPDATA%\inventory-manager-mini` から統合データ領域の `inventory\inventory.db` へ安全に移行する。 |
| 現行 DB の選択取込 | ファイル選択ダイアログから任意の現行 `inventory.db` を指定し、検査・照合後に初回取込できる。 |
| 共通マスタ移行 | 在庫のクライアント・担当者を共通 DB へ追加、または既存の共通クライアント・担当者へ対応付ける。 |
| 共通復旧 | 在庫 DB を統合ホストの復旧、スキーマ移行、ZIP バックアップ・復元へ登録する。 |
| 配布統合 | in-repo の統合 PyInstaller / Inno Setup / 対応ソース基盤へ在庫資産を追加する。 |

### 1.2 今回は行わないこと

- `items`、`stock_movements`、`active_stocktakes` の既存整数外部キーを UUID へ一括置換する。初回統合ではローカル整数 ID を保持し、共通 UUID との対応表を使う。
- 在庫データを業務日誌へ自動記載する。
- 検針アプリの場所・担当者・クライアントを在庫マスタと自動共有する。
- 在庫の独自設定を共通設定画面へすべて移す。
- 移送と同時に在庫の機能追加・画面改修を行う。
- 統合版の配布安定前に移送元リポジトリのソースを削除する。

## 2. 棚卸し結果

移送元 `inventory-management-app` には、Git 追跡対象として 157 ファイルがある。

| 区分 | ファイル数 | 主な内容 | 方針 |
| ---: | ---: | --- | --- |
| `src/` | 54 | 在庫パッケージ、スキーマ SQL | 原則そのまま移送 |
| `tests/` | 55 | 単体・UI・Playwright・性能テスト | `tests/inventory_manager_mini/` へ移送 |
| `docs/` | 17 | 企画書、開発計画書、完了済み計画 | `docs/inventory/` へ移送・再編 |
| `packaging/` | 16 | アイコン、spec、ISS、ライセンス、対応ソース manifest | 統合配布資産へ統合 |
| `scripts/` | 5 | バンドル検査、版数検査、ダミーデータ、依存ソース取得、ブラウザ probe | 重複検査後に取捨選択 |
| `.github/` | 3 | ガイド、CI、Release | 既存ファイルへ統合 |
| ルート | 7 | `pyproject.toml`、`uv.lock`、README、LICENSE 等 | コピーせず統合先へ反映 |

ソース資産は約 0.61 MB、テスト資産は約 1.11 MB、追跡対象の配布文書は約 0.39 MB である。

### 2.1 実装資産

在庫パッケージは次の構成で移送する。

```text
src/inventory_manager_mini/
├── __init__.py
├── __main__.py                  # 単体互換入口として残す
├── app.py                       # 入口として残すが、統合時は runtime.py を使用
├── config.py                    # PR ③ で共通パスへ接続
├── core/
│   ├── errors.py
│   ├── fifo.py
│   ├── mobile_stocktake.py       # HTML / JS / 途中保存を Python 文字列内に保持
│   ├── models.py
│   ├── reports.py
│   ├── services.py
│   └── timeutil.py
├── db/
│   ├── backup.py
│   ├── connection.py
│   ├── integrity.py
│   ├── migrations.py
│   ├── repositories.py
│   ├── schema_v3.sql
│   ├── schema_v4.sql
│   ├── schema_v5.sql
│   ├── schema_v6.sql                 # 移送元の現行 v6 を凍結
│   └── schema.sql                    # 統合後 v7
└── ui/
```

在庫パッケージの依存は標準ライブラリ、PySide6、platformdirs を中心とし、統合先の既存ランタイム依存に追加パッケージは不要である。Qt Charts は在庫ダッシュボードで使用するため、統合配布で Qt Charts の同梱を維持する。

### 2.2 リポジトリごとの設定

次の項目は、移送元から上書きコピーしない。

| 移送元 | 対応先 | 処理 |
| --- | --- | --- |
| `pyproject.toml` | `pyproject.toml` | 在庫パッケージ、entry point、strict 範囲、coverage のみ統合。依存表は現行 lock に合わせて更新する。 |
| `uv.lock` | `uv.lock` | コピーせず `uv lock` / `uv sync` で再生成する。 |
| `tests/conftest.py` | `tests/conftest.py` / `tests/inventory_manager_mini/conftest.py` | `pytest_addoption`、性能 skip、共通 `qapp_args` はルート conftest に集約し、在庫固有 fixture は在庫用 conftest に分離する。 |
| `.github/workflows/ci.yml` | `.github/workflows/ci.yml` | 在庫のカバレッジ閾値、Qt / Playwright 要件だけを統合する。既存 job の全置換は禁止。 |
| `.github/workflows/release.yml` | 現行配布 workflow | 在庫単体版を移さず、統合版の Release に対応させる。 |
| `.github/copilot-instructions.md` | `.github/copilot-instructions.md` | 在庫の層・DB・時刻規約を在庫パッケージ固有ルールとして統合する。 |
| `README.md` | `README.md` | 在庫の基本操作を統合利用者向けに再編し、単体起動・単体インストール手順は廃止予定として扱う。 |
| `LICENSE` | `LICENSE` | 両方 MIT のため重複コピーしない。著作権表示を統合版ライセンスへ確認する。 |
| `.gitignore` / `.gitattributes` | 同名ファイル | 差分確認の上で必要項目のみ統合し、既存内容を置換しない。 |

### 2.3 文書

次の対応で移送する。

```text
移送元
  docs/plan/ローカル在庫管理アプリ企画書.md
  docs/plan/ローカル在庫管理アプリ開発計画書.md
  docs/plan/implemented/*

移送先
  docs/inventory/企画書/
  docs/inventory/ローカル在庫管理アプリ開発計画書.md
  docs/inventory/implemented/*
```

完了済み計画は凍結資料として内容を保持する。文書内のリポジトリ相対リンク、旧起動コマンド、旧保存先、単体 Release の案内を検索し、次の区分を明示する。

- 当時の実装記録: 歴史資料として原文を保持
- 現行仕様の正本: 統合後のパス・起動方法・版数へ更新

### 2.4 テスト

移送元の `tests/*.py` は `tests/inventory_manager_mini/` へ入れる。これにより、次の既存 fixture・定数名との衝突を避ける。

- `tests/building_manager_mini/`
- `tests/meter_reading_mini/`
- `tests/work_log_mini/`

`tests/fixtures/mobile_stocktake_prototype.html` は `tests/inventory_manager_mini/fixtures/` へ移す。

`pytest_addoption` はルート `tests/conftest.py` に置く。`--run-perf` と collection hook、各アプリで共通利用する session-scoped `qapp_args` も同ファイルへ集約し、既存の `tests/meter_reading_mini/conftest.py` から重複定義を除く。在庫固有 fixture は `tests/inventory_manager_mini/conftest.py` に置く。

移送時に `tests/inventory_manager_mini/__init__.py` を追加し、`from tests.conftest import ...` を在庫専用 conftest への import に更新する。`Path(__file__).resolve().parents[1]` でリポジトリルートを参照するテストは、移設後の階層に合わせて修正する。単体 Release workflow の存在を前提とするテストは移送せず、単体 package version の一致検査は統合後の版数方針に合わせる。通常テストの受入条件は、こうした単体配布専用テストを除いた対象件数・失敗 0 とする。

### 2.5 スクリプト

| スクリプト | 判断 |
| --- | --- |
| `generate_dummy_data.py` | 在庫用名前へ変更して移送 |
| `create_mobile_stocktake_indexeddb_probe.py` | 在庫用名前へ変更して移送 |
| `check_bundle.py` | 統合 `build_windows.py` / `build_distribution.py` の検査へ機能を移植し、重複スクリプトは作らない |
| `check_release_version.py` | 単体版数チェックは移送しない。統合版チェックを継続する |
| `fetch_dependency_sources.py` | 依存版が統合 manifest にすべて含まれているか再監査し、移送元版の manifest をコピーしない |

### 2.6 配布資産

#### そのまま利用候補

- 在庫アイコン: `packaging/app.ico`
  - タイル表示用 PNG を新規生成または変換し、`src/building_manager_mini/assets/inventory.png` に置く。
  - 単体 ico は旧在庫リポジトリの履歴保全後に廃止する。
- ライセンス本文
  - `GPL-3.0.txt`
  - `Qt-third-party-licenses.txt`
  - その他、実際の統合バンドルに含まれる通知

#### 統合先へ機能を移植

- `inventory-manager-mini.spec`
  - 在庫 schema・PySide6.QtCharts・PySide6.QtPrintSupport・印刷モジュールを統合 spec へ追加する。
  - `ui/dialogs` 等の namespace package 内の動的 import を漏らさないよう、在庫の全 `.py` を hidden imports に収集する（`collect_submodules` と `__init__.py` の追加、または `.rglob("*.py")` による明示収集）。
  - 単体 entry point、exe 名、単体 metadata の除外をそのままコピーしない。
- `inventory-manager-mini.iss`
  - 在庫専用 AppId、単体 exe 名、単体データ保護ロジックをコピーしない。
  - 旧在庫版から統合版へのアップデート時にデータを保持する案内・移行は、統合 installer の別作業として設計する。
- `build.ps1`
  - 統合 `scripts/build_windows.py` と `scripts/build_distribution.py` が正とするためコピーしない。

#### 再監査が必要

統合先の依存ソースは在庫版より新しい Qt / PySide6 等を固定しているため、在庫版の `manifest.json` をそのまま合流しない。統合バンドルを実際に作成した後、次を再照合する。

- QtCharts を含む同梱ファイル
- Qt / PySide6 の実版
- PyInstaller の実版
- 対応ソースの SHA256
- ライセンス・対応ソース文書
- `source-files.txt` と `bundle-files.txt`
- `building_manager_mini/db/schema_v2.sql`、在庫の `schema_v6.sql` / `schema.sql`、`assets/inventory.png` の実 exe への収録

### 2.7 移送対象外

次は Git 追跡していない生成物・機密化し得るローカル状態であり、リポジトリ間で移さない。

- `.venv/`
- `.pytest_cache/`
- `.ruff_cache/`
- `.pytest-tmp/`
- `__pycache__/`
- `.coverage`
- `build/`
- `dist/`
- `packaging/dependency-sources/*.tar.gz`
- `packaging/dependency-sources/*.tar.xz`
- `*.db`、`*.db-wal`、`*.db-shm`
- ログ、実利用データ、バックアップ

対応ソースの取得済みアーカイブも移送しない。統合先 manifest から再取得・再検証する。

## 3. 統合先の構成

### 3.0 在庫の共通マスタ統合方式

在庫 DB では現在、クライアントと担当者の ID が整数であり、`items`、`stock_movements`、`active_stocktakes` から参照されている。統合共通 DB ではクライアントと担当者の ID が UUID である。

運用中の履歴を保全するため、初回移行では在庫 DB の整数外部キーを直接 UUID へ書き換えず、次の責務分離を採用する。在庫 DB の現行スキーマは v7 とし、移送元の v6 を `schema_v6.sql` として凍結したうえで、v7 に系統メタデータを追加する。

```text
共通 DB
  clients                    # クライアントの正本
  staff                      # 担当者の正本
  client_legacy_id_map       # 追加: inventory のローカル整数 client ID ↔ 共通 UUID
  staff_legacy_id_map        # 既存: inventory のローカル整数 staff ID ↔ 共通 UUID

在庫 DB
  inventory_app_metadata
    source_database_id       # 在庫 DB の系統 UUID
  clients                    # 共通 DB から同期した参照用ローカル表
  staff                      # 共通 DB から同期した参照用ローカル表
  items / stock_movements / active_stocktakes
                             # 既存の整数 ID を保持
```

在庫ローカルの `clients` / `staff` は、共通 DB の表示情報と既存 FK を保つためのスナップショットとする。利用者は在庫画面からローカル表へ直接書き込まず、共通設定画面で追加・改名・有効化・無効化する。

共通 DB の対応表は、キーを `(source_application, source_database_id, legacy_*_id)` とする。
加えて同一系統内で共通 UUID を複数の旧 ID に割り当てないよう、各対応表に
`UNIQUE (source_application, source_database_id, client_id)` /
`UNIQUE (source_application, source_database_id, staff_id)` を設ける。

- `source_application`: `"inventory"`
- `source_database_id`: 在庫 DB 固有の系統 UUID
- `legacy_client_id` / `legacy_staff_id`: 在庫 DB 内の整数 ID
- `client_id` / `staff_id`: 共通 DB の UUID

同じ履歴用 ID を持つ別の在庫 DB は `source_database_id` が異なるため衝突しない。バックアップ ZIP から同じ DB を復元した場合は、同じ系統 UUID と対応表を再利用する。

初回移行では、旧在庫の各クライアント・担当者について次から選択させる。共通マスタへの追加名は前後空白を除いた非空文字列とし、クライアントには共通設定と同じ `max(display_order, default=-1) + 1` 方式で表示順を採番する。

1. 既存の共通マスタへ統合する
2. 共通 DB へ新規追加する
3. 氏名を変更して共通 DB へ新規追加する

候補提示用の名前正規化は `NFKC`、前後空白除去、連続空白圧縮、`casefold` を用いるが、候補表示だけに使い、自動統合しない。共通 DB の既存名および同一移行内の追加名と衝突する場合は、既存への明示的な対応付けまたは改名を求める。確定前に候補一覧、参照件数、在庫 / 共通の有効状態、追加・対応・未解決となる件数を表示する。1 対 1 制約のため、既に他の旧 ID に割り当てた共通マスタは選択不可とする。同じ共通マスタへ複数の旧 ID を統合する N 対 1 の履歴 FK 変換は本フェーズの対象外とする。無効化済みの在庫マスタも過去履歴の表示に必要なため、省略せず照合対象にする。

初回フローは、ホスト起動時に全利用者へ強制せず、在庫タイルを初めて選択した時点で統合側に `inventory.db` がない場合にだけ開始する。利用者は検出済み旧 DB の取込、任意の `inventory.db` の選択、または新規開始を選べる。旧 DB が見つからない場合も新規開始を明示選択できる。

移行元は次の優先順で候補にする。

1. 旧既定保存先の `inventory.db` を検出する。
2. 旧 `INVENTORY_MANAGER_MINI_DATA_DIR` が明示されている場合は、その直下の `inventory.db` を検出する。
3. 上記で見つからない場合、または別フォルダーで運用している場合は「現行の inventory.db を選択」から指定する。

選択した DB は原本を直接開いて移行しない。利用者に旧在庫アプリの終了を確認した後、SQLite backup API で読み取り整合性を確保し、一時候補へ複製する。検査・schema 移行・マスタ照合・最終確認は一時候補に対して行う。取消・検査失敗・移行中断のいずれでも、選択元の DB、`-wal`、`-shm`、`-journal` を変更・削除しない。

新しい統合保存先に在庫 DB が既にある場合、別の `inventory.db` は上書き取込しない。初回取込は「統合側の在庫 DB がない状態」だけで使い、既存統合データの置換は共通 ZIP 復元へ限定する。

旧 DB がない新規開始では、v7 の在庫 DB と `source_database_id` を新規作成し、既存共通マスタをローカル表と対応表へ同期する。同期・メタデータ付与・DB 作成は共通 DB と在庫 DB を同一 recovery operation の対象とし、中断時に一方だけが公開された状態を復旧する。

ランタイム起動時と共通設定保存後には、対応表を使って在庫ローカル表を共通 DB から同期する。同期はトランザクション内で行い、名前変更が複数行にまたがる場合は、まず変更対象を一時名へ退避してから最終名を反映し、`UNIQUE(name)` 衝突を避ける。

- 対応済みローカル行: 共通 DB の名称・有効状態へ更新
- 対応表のない既存共通行: 新しいローカル ID と対応表を追加
- 共通 DB から参照先が消えた対応: 起動を拒否して復元を案内
- 同じ共通 UUID を複数ローカル ID へ割り当てた対応: 整合性エラーとして拒否
- 同期が未完了なら在庫アプリを開かない
- 表示名・有効状態のみを同期し、ローカル整数 ID と棚卸対象は維持する。進行中棚卸中の同期も許可し、その状態での完了・取消をテストする。

在庫タイル選択時に初回取込または新規初期化が必要で、検針・業務日誌など別ランタイムが接続中の場合は、ホストが各ランタイムの `can_leave()` を確認する。全アプリ画面と DB 接続を安全に閉じた後にのみ共通 DB を含む operation を適用し、完了後は終了済みランタイムを破棄して再生成する。いずれかのアプリが離脱不可なら処理を延期し、既存 DB を変更しない。

### 3.1 ソース

```text
src/
  building_manager_mini/
  meter_reading_mini/
  work_log_mini/
  inventory_manager_mini/       # 新規
```

パッケージ名は `inventory_manager_mini` のままとし、初回移送で名称変更・大規模リファクタリングをしない。

`inventory_manager_mini/core/` と `inventory_manager_mini/db/` は、移送元のアーキテクチャ規約を維持する。

- `core` / `db` から PySide6 を import しない。
- UI は Service だけを経由して DB 操作する。
- DB から Service / UI を import しない。
- 日時は在庫 `core/timeutil.py` に集約する。
- 在庫の業務ロジックは共通基盤へ移さず、まずパッケージ境界を保つ。

### 3.2 テスト・文書

```text
tests/inventory_manager_mini/
docs/inventory/
```

この配置により、統合ホストの共通テストと在庫固有テストの役割を分離する。

### 3.3 保存先

```text
<BUILDING_MANAGER_MINI_DATA_DIR>/
  common/common.db
  meter_reading/meter_reading.db
  work_log/work_log.db
  inventory/inventory.db
  backups/
  logs/app.log
  ui_settings.json
```

`AppPaths` に `inventory_dir` と `inventory_db_path` を追加する。`inventory_db_path` は `AppPaths.from_root()` の唯一の保存先定義とし、在庫ランタイムは独自に `%APPDATA%` を再計算しない。`StartupPaths` に `legacy_inventory_db_path` を追加し、旧在庫データ・ログ領域と統合保存先の重複を既存の `_overlaps` と同様に拒否する。

在庫 UI 設定は統合ホストの `ui_settings.json` を直接フラット形式で上書きしない。統合起動時は共通 `shared` のフォント設定を読み書きし、ラベル位置補正値を `applications["inventory"]` に保存するアダプタを `AppContext` 経由で注入する。単体起動では既存のフラット形式を維持する。

## 4. 実施手順

### Gate 0: 移送元・移送先の状態確定

- [ ] BM-Phase 7 の未コミット変更をコミット、stash、または別 worktree に分離する。
- [ ] `meter-reading-app-mini` の作業ツリーが、移送元のファイル追加以外で既知のクリーン状態であることを確認する。
- [ ] `inventory-management-app` の基準を `a71e6a67a77d` に確認し、移送時点の未追跡ファイルを拒否する。
- [ ] 移送元と移送先で `uv run pytest`、Ruff、Pyright の基準結果を記録する。
- [ ] 在庫の v1〜v6 DB と、共通 DB の v1・v2 DB を一時領域に用意し、現行の移行・バックアップ・復元結果を基準として保存する。
- [ ] 実利用 DB、ログ、バックアップを移送作業の入出力に含めないことを確認する。

### PR ①: 資産移送・設定・テスト合流

PR 内のコミットを分け、最初のコミットで移送内容の同一性を確認し、次のコミットで CI が通る統合設定にする。PR 単位では常にビルド・テスト可能な状態を保つ。

- [ ] `src/inventory_manager_mini/`、`tests/`、`docs/plan/`、配布文書、在庫アイコンを配置する。
- [ ] Commit 1 でソース・テスト等を可能な限り無改変で配置し、移送前後の追跡ファイル SHA-256 を照合する。
- [ ] Commit 2 で `pyproject.toml` の wheel packages、Ruff first-party、Pyright strict、coverage source を統合する。
- [ ] ルート `tests/conftest.py` を新設し、`pytest_addoption` / `--run-perf` hook / 共通 `qapp_args` を置く。在庫固有 fixture は `tests/inventory_manager_mini/conftest.py` に分離し、既存 meter-reading conftest の重複 fixture を解消する。
- [ ] `tests/inventory_manager_mini/__init__.py` を追加し、`tests.conftest` imports と `parents[1]` などリポジトリルート前提の参照を移設先に合わせる。
- [ ] 単体 Release workflow に依存するテストは移送せず、版数 smoke test を統合版の仕様へ更新する。
- [ ] `uv.lock` はコピーせず統合プロジェクトで再生成する。Playwright / Qt / 性能 test marker を CI に加える。
- [ ] 在庫 `core` / `db` coverage 90% gate を追加し、既存の全体 coverage gate への影響を事前計測する。
- [ ] この PR では在庫の機能・スキーマ変更、ホスト登録は行わない。

受入条件:

- [ ] 単体配布専用テストを除く移送元通常テストが対象件数で成功する。
- [ ] `--run-perf` を付けない性能テストが明示的に skip される。
- [ ] Playwright のスマホ棚卸テストが Windows / Ubuntu で動作する。
- [ ] Ruff / Pyright / 既存・在庫 coverage gate を壊さない。

### PR ②: 共通 DB v3・在庫 DB v7 スキーマ

- [ ] 現行共通 schema v2 を `schema_v2.sql` として凍結し、v3 に `client_legacy_id_map` を追加する。
- [ ] 共通 DB の migration steps を隣接版差分として一般化し、v1 → v2 → v3 と v2 → v3 を保全付きで実行できるようにする。
- [ ] `migrate_common_database_v1` を版を問わない移行処理へ一般化し、移行開始版に応じた rollback / completion 検証を実装する。
- [ ] 在庫の移送元 v6 schema を `schema_v6.sql` として凍結し、`inventory_app_metadata` を含む v7 を新しい `schema.sql` とする。
- [ ] v7 に `source_database_id` の UUID 制約を追加する。単体起動では未付与を許容し、統合運用・共通 DB 間検査では必須とする。
- [ ] 移送元 v1〜v6 から v7 への schema 移行をテストする。v1〜v6 は初回取込候補用とし、共通マスタ対応を伴わない統合先 DB の直接移行に流用しない。
- [ ] 共通 schema v1 / v2 / v3 および在庫 schema v1〜v7 の作成・検査・移行をテストする。

### PR ③: 共通基盤・保存先・設定・バックアップ登録

- [ ] `AppPaths` / `StartupPaths` に inventory パスと `legacy_inventory_db_path` を追加し、`ensure_dirs()`、環境変数検証、旧領域との overlap 拒否を実装する。
- [ ] `ui_settings.json` 用の在庫設定アダプタを実装する。統合時は共通フォント設定を `shared` に、ラベル補正を `applications["inventory"]` に保存し、単体起動は既存フラット形式を維持する。
- [ ] 在庫 `RegisteredDatabase` / `BackupDatabase` を `inventory` 識別子で登録し、スキーマ検査、業務整合性、共通 DB 間検査を用意する。
- [ ] 共通 v3 の client map と既存 staff map を `source_application="inventory"` で検証し、source DB lineage ごとに 1 対 1 であることを確認する。
- [ ] 4 DB ZIP（common / meter-reading / work-log / inventory）を登録し、在庫なしの旧 2 DB / 3 DB ZIP との後方互換性を保つ。
- [ ] `ApplicationDatabaseMigration` / host startup validation を拡張し、旧在庫 v1〜v6 を一般の自動 schema migration と区別して「初回取込 handler へ委譲する版」として表現できるようにする。既存契約の必須 `supported_legacy_versions` を空集合にする回避策や、対応表を作らずに v7 へ直接移行する処理は設けない。
- [ ] 在庫 `has_business_date_dependencies` は進行中の `active_stocktakes` がある場合のみ `True` とし、共通タイムゾーン変更の可否と同期する。
- [ ] 在庫の UTC 日時を維持し、共通設定のタイムゾーンを在庫 `AppContext` / Services / UI に提供する。設定変更後に表示・集計を再読込する。

### PR ④: ホスト登録・InventoryRuntime・共通マスタ同期

- [ ] `inventory_manager_mini/runtime.py` に `InventoryRuntime` を実装し、DB 接続・`AppContext`・`MainWindow`・ダッシュボードの所有と順序付き shutdown を行う。
- [ ] `register_application()` を `application_id="inventory"`、表示名「在庫」、在庫アイコンで登録する。entry point は既存アプリに合わせ `inventory_manager_mini.app:register_application` とし、`app.py` から再公開する。
- [ ] アプリ選択画面へ戻った後の再選択では同じ画面を再利用する。離脱不可のモーダル／未保存編集では `can_leave()` が拒否する。
- [ ] `DashboardWindow` は離脱時に閉じ、復元前と shutdown 時にも DB 接続を保持しないことを保証する。
- [ ] 統合起動時の「ファイル → 終了」はホストのアプリ選択へ戻る動作にし、在庫画面から `QApplication.quit()` を呼ばない。単体起動時の従来終了は維持する。
- [ ] 低在庫通知は画面遷移完了後に一度だけ遅延表示する。
- [ ] 在庫 UI のクライアント・担当者操作はホストの共通設定 callback を使い、在庫固有マスタだけを `MasterDialog` で管理する。単体起動時は従来の 5 タブを保つ。
- [ ] 起動時・共通設定保存後のローカル同期を実装する。名称の一括変更は一時名へ退避してから適用し、unique 制約を保つ。
- [ ] 新規開始時に inventory DB を作成し、系統 UUID・共通マスタ対応表・在庫ローカル snapshot を整合させる。
- [ ] バージョン情報・ライセンス案内を統合アプリ名、統合バージョン、統合配布ライセンスへ切り替える。
- [ ] 単体 `python -m inventory_manager_mini` 互換入口と単体設定・DB 起動を維持する。

### PR ⑤: 初回取込・共通マスタ照合・中断復旧

- [ ] 初回移行 UI は「在庫」タイル選択時、統合側の inventory DB がない場合だけ表示する。旧 DB 取込・任意ファイル選択・新規開始を提示する。
- [ ] 旧既定保存先と明示された `INVENTORY_MANAGER_MINI_DATA_DIR` を候補検出し、別 DB はファイル選択から指定できるようにする。
- [ ] 旧アプリ終了を案内し、SQLite backup API で一時候補を作る。選択元 DB と sidecar を読み書き・削除しない。
- [ ] 原本および sidecar の読取前後の file signature / SHA-256 不変を確認する。候補の schema 移行後は、候補の検査・照合完了から公開直前までの hash と件数を比較する。
- [ ] ディレクトリ、非 SQLite、未対応版、破損、読み取り不可、統合側の現行 DB 自身の選択を識別して拒否する。統合先 DB が存在する場合は初回取込で上書きしない。
- [ ] 候補を v7 へ移行し、schema / integrity / 集計 / FIFO / 棚卸 snapshot を検査する。
- [ ] 旧クライアント・担当者の参照件数・有効状態と共通マスタ候補を示し、全行について既存共通への対応、新規追加、改名追加を明示確定させる。
- [ ] 無効状態を保持し、既存マスタ名との重複や同一系統の 1 対 1 制約を最終確認で検証する。
- [ ] 新規共通マスタ UUID、在庫系統 UUID、ローカル ID 対応表を候補へ反映する。
- [ ] 他アプリが接続中なら全 runtime の離脱可否を確認し、接続を閉じてから共通 DB と在庫 DB を recovery operation で公開する。終了済み runtime は破棄し再生成する。
- [ ] operation 中断・失敗時に共通 DB と在庫 DB の両方を移行前へ戻し、片側だけの反映を残さない。原本と旧保存先は自動削除しない。
- [ ] recovery record の operation kind は `"inventory_initial_migration"` として検証経路を明示し、汎用 recovery validation と初回移行後の共通 DB 間検査を分ける。
- [ ] restore-only 時に必要な DB ID を登録情報から構築し、既存 inventory DB がある場合は必須対象に含める。`work-log` 等の個別 ID ハードコードを増やさない。
- [ ] 旧・新 DB が両方ある状態、取消、再試行、破損候補、移行後の復旧をテストする。

### PR ⑥: 配布資産・統合 exe / installer

- [ ] 統合 spec の `hiddenimports` に inventory runtime、`PySide6.QtPrintSupport` と在庫 namespace package / 動的 import 対象を漏れなく追加する。
- [ ] 在庫 `.py` 全体の収集（`__init__.py` 追加＋`collect_submodules`、または `.rglob("*.py")`）を実装し、動的 import されるダイアログを exe で検証する。
- [ ] 統合 spec と `build_windows.py` の `datas` / `REQUIRED_FILES` に共通 `schema_v2.sql`、在庫 `schema_v6.sql` / `schema.sql`、inventory tile asset を追加する。
- [ ] `PySide6.QtCharts` / `PySide6.QtPrintSupport` と Qt DLL の同梱・除外規則を実 exe で検証する。
- [ ] entry point metadata に `inventory` が含まれること、タイル表示・起動・主要ダイアログ・印刷を確認する。
- [ ] 統合 installer の AppId を維持し、在庫単体 installer は同梱しない。
- [ ] 統合 GPL / Qt 通知・対応ソースと dependency manifest を実バンドルの版・SHA-256 に合わせて監査する。
- [ ] `bundle-files.txt` / `source-files.txt` を実ビルドから再生成し、対応ソース ZIP の在庫資産収録を確認する。

### PR ⑦: 文書・移送元廃止

- [ ] 統合 README に在庫の起動、操作、保存先、初回取込、設定、復元方法を追加する。
- [ ] 在庫の正本開発計画書を `docs/inventory/` 内で現行仕様へ更新する。
- [ ] 実装済みの本計画書を `implemented/` へ凍結する。
- [ ] Windows / Ubuntu の統合 CI、配布ビルド、自己利用環境で旧 DB の初回取込・起動・操作・ZIP backup / restore を検証する。
- [ ] 統合版の配布を確定してから移送元 README に開発移行を記載し、移送元を archive または read-only にする。
- [ ] 実データの旧保存先は移行確認が完了するまで自動削除しない。

## 5. 共通マスタ統合の確定仕様

共通マスタ統合は資産移送と同じ Phase 9 に含め、運用データの初回移行時に完了させる。

在庫 DB のクライアント・担当者は整数 ID (`INTEGER`) を保持し、統合共通 DB は UUID (`TEXT`) を保持する。既存履歴列の型は変更せず、対応表とスナップショット同期で統合する。

```text
client_legacy_id_map
  source_application TEXT
  source_database_id TEXT
  legacy_client_id INTEGER
  client_id TEXT
  PRIMARY KEY (source_application, source_database_id, legacy_client_id)
  UNIQUE (source_application, source_database_id, client_id)

staff_legacy_id_map
  source_application TEXT
  source_database_id TEXT
  legacy_staff_id INTEGER
  staff_id TEXT
  PRIMARY KEY (source_application, source_database_id, legacy_staff_id)
  UNIQUE (source_application, source_database_id, staff_id)
```

- [ ] 在庫 DB に `inventory_app_metadata.source_database_id` を追加する。
- [ ] 共通 DB schema v3 にクライアント対応表を追加する。共通 DB v2 を凍結し、v1 → v2 → v3 と v2 → v3 の両経路を保全付きで移行する。
- [ ] 既存の担当者対応表は検針と在庫で `source_application` により分離する。
- [ ] 既存共通マスタへの統合は氏名だけで自動確定せず、利用者が各行を選ぶ。
- [ ] 同一系統内で 1 つの旧 ID は 1 つの共通 UUID に、1 つの共通 UUID は 1 つの旧 ID にだけ対応する。
- [ ] 在庫のローカル表は共通設定を反映するスナップショットとし、画面から共通のクライアント / 担当者を直接更新しない。
- [ ] 統合起動時、在庫 UI のクライアント・担当者操作はホストの共通設定画面を開く。`MasterDialog` は発注主体・カテゴリ・保管場所の在庫固有 3 タブとし、単体起動では既存 5 タブを維持する。
- [ ] マスタ対応 UI は共通 UUID の重複割当を禁止し、N 対 1 の履歴 FK 統合は本フェーズで行わない。
- [ ] 名称候補の正規化（NFKC、trim、空白圧縮、casefold）は候補提示だけに使う。保存時は共通設定と同じく trim 済み非空名を要求し、重複を明示処理する。
- [ ] 共通クライアントの `display_order` は既存最大値 + 1 から旧 ID 順で採番する。
- [ ] ローカル名同期は一時名を使う二段階更新とし、名称入れ替え時も `UNIQUE(name)` を維持する。
- [ ] 棚卸進行中でも表示名・有効状態の同期は許可し、棚卸完了・取消を検証する。
- [ ] 発注主体、カテゴリ、保管場所は在庫固有マスタとして在庫 DB に残す。
- [ ] タイムゾーンは共通設定を表示・集計・レポートに適用し、在庫の既存 UTC 日時を移行時に書換えない。
- [ ] `has_business_date_dependencies` は進行中のスマホ棚卸がある場合のみ `True` とする。履歴日時は UTC 保存で再集計可能なため、履歴の存在だけでは共通タイムゾーン変更をロックしない。
- [ ] 共通マスタ対応表を初回取込、新規 DB 初期化、modern ZIP 復元で検査する。単体 `.db` の復元・上書き機能は設けず、初回取込（統合 DB が未作成の場合のみ）と共通 ZIP 復元に限定する。

## 6. 依存関係と品質ゲート

### 6.1 必須コマンド

```powershell
uv sync --locked
uv run ruff check
uv run ruff format --check
uv run pyright
uv run pytest --cov
uv run pytest --run-perf
```

Windows / Ubuntu の必須 CI として、次を残す。

- 在庫単体に相当するテスト
- Qt UI テスト
- Playwright スマホ棚卸テスト
- 在庫 core / db の coverage 90% 以上
- 在庫を加えた後も統合リポジトリ全体の coverage 90% gate を維持する
- クライアント・担当者の既存共通統合、新規追加、改名追加、無効状態の各テスト
- 共通 DB と在庫ローカル表の同期・不整合検出
- 共通 DB v1 / v2 → v3、在庫 v1〜v6 → v7、および既存 v7 の検査
- 名称入替え、正規化名重複、1 対 1 対応制約、表示順採番、棚卸中のマスタ同期
- 起動時の初回取込・新規開始、別アプリ接続中の離脱確認、runtime 再生成
- 統合 `ui_settings.json` と単体表示設定の相互非破壊
- 共通ホスト・検針・業務日誌の既存テスト

性能テストは通常 CI では skip、専用計測時に `--run-perf` で実行する。

### 6.2 依存境界テスト

既存の在庫 `test_dependency_rules.py` を維持し、追加で次を検証する。

- [ ] 在庫 `core` / `db` が `building_manager_mini` に直接依存しない。
- [ ] 在庫 UI がホストの共通設定 / backup dialog を直接 import せず、runtime から渡された callback を使う。
- [ ] 共通 `building_manager_mini` が在庫パッケージを import せず、entry point 経由で登録する。
- [ ] 在庫テストが移送元のパスや固定ユーザーディレクトリへ依存しない。
- [ ] 在庫 UI 設定は注入された store 経由で読み書きし、統合 `ui_settings.json` の共通・他アプリ設定を破壊しない。
- [ ] PyInstaller の実 exe から namespace package / 動的 import 対象の画面を開ける。

## 7. リスクと対策

| リスク | 対策 |
| --- | --- |
| 移送先が現在 dirty のため既存変更を上書きする | Gate 0 で BM-Phase 7 を確定し、クリーンな feature branch から開始する。 |
| 統合 `pyproject.toml` と在庫 lock の依存版が異なる | lock をコピーせず、統合プロジェクトで解決・再生成する。 |
| 在庫 `MainWindow.close()` が QApplication 全体を終了する | runtime へ責務を移し、全体終了呼出しを削除する。 |
| 在庫画面の独自 backup / restore が共通復元と競合する | UI の入口を callback 化し、DB 置換はホスト shutdown 後だけ許可する。 |
| 在庫と共通 DB の ID 型が異なる | 在庫の整数 FK を保持し、系統別の対応表とローカルスナップショット同期を使う。 |
| 共通マスタへ統合する判断を誤る | 同名を候補表示に限り、利用者の1件ごとの明示確定と最終確認を必須にする。 |
| 共通設定変更後に在庫ローカル表が古くなる | 設定保存 callback と、在庫画面を開く前の同期・検査を二重化する。 |
| 対応が復元後に失われる | 対応表を共通 DB、系統 UUID を在庫 DB に保存し、両 DB を組として検査・復元する。 |
| 旧 DB からの自動移行で実データを失う | backup API、検査、原子的配置、旧ファイル非削除を必須にする。 |
| 移送元と移送先の一方だけが開発される | 統合版受入まで移送元を read-only freeze し、並行修正は cherry-pick / 再移送方針を決める。 |
| Qt Charts / GPL 通知の不足 | 実バンドルのファイル一覧から対応ソース・通知を再監査する。 |
| 在庫テスト fixture と統合 fixture の衝突 | `tests/inventory_manager_mini/` と専用 conftest に分離する。 |
| 旧 installer と統合 installer の更新関係が不明確 | AppId の変更・既存アンインストール・データ移行は配布作業で個別に検証する。 |
| 共通 DB v3 化で旧 v1 / v2 と復元候補の扱いが漏れる | schema v2 を凍結し、隣接版移行、rollback、ZIP candidate、PyInstaller data を v1 / v2 / v3 で検証する。 |
| 初回移行中に別アプリが共通 DB 接続を保持する | 全 runtime の離脱を確認し、接続 close 後に共通・在庫 DB operation を適用する。離脱できない場合は開始しない。 |
| 統合 UI 設定を在庫設定が上書きする | 設定 store adapter を注入し、統合時は共通 `shared` と `applications["inventory"]` のみを更新する。 |
| 在庫履歴のローカル時刻表示がアプリごとに異なる | 共通 timezone provider を全表示・集計へ伝播し、設定保存後に再読込する。 |

## 8. 完了条件

- [ ] 157 追跡ファイルの棚卸し表と、統合先での処理方針が確定している。
- [ ] 生成物・実データ・秘密情報を移送していない。
- [ ] 在庫の通常テスト、UI、Playwright、性能基準が移送先で再現する。
- [ ] アプリ選択画面から在庫を開き、戻り、再選択、終了できる。
- [ ] 共通 DB v1 / v2 が v3 へ保全付きで移行し、在庫 DB v1〜v6 が初回取込で v7 へ移行する。
- [ ] 在庫設定の保存で `ui_settings.json` の共通・他アプリ設定を保持する。
- [ ] 旧在庫 DB を新保存先へ移行しても元ファイルが残る。
- [ ] 任意に選択した現行の `inventory.db` から、初回移行・共通マスタ照合・取込を完了できる。
- [ ] 旧 DB がない環境から新規開始し、在庫 DB・系統 UUID・共通マスタ対応表を作成できる。
- [ ] 取込元ファイルと sidecar、または失敗前の原本を変更しない。
- [ ] 運用中の在庫クライアント・担当者を、既存共通マスタへの統合または共通 DB への新規追加として照合できる。
- [ ] 共通 DB と在庫ローカル表の対応が 1 対 1 で、起動時と復元後に検査される。
- [ ] 共通タイムゾーンが在庫の表示・集計に反映され、進行中棚卸中のみ変更が拒否される。
- [ ] 在庫の既存 `items`・履歴・棚卸状態が移行後も同じ整数 ID 参照で保持される。
- [ ] 4 DB ZIP の作成・復元・中断復旧が在庫を含めて成功する。
- [ ] Windows exe と installer に在庫機能・アイコン・schema・必要ライセンスが含まれる。
- [ ] README と在庫正本の保存先・起動方法・復元方法が統合版を示す。
- [ ] 統合版の検証完了までは移送元を削除せず、その後に read-only / archive へ移行する。

## 9. 推奨開始順

1. BM-Phase 7 の現在の配布変更を先に確定または分離する。
2. `PR ①: 資産移送・設定・テスト合流` を行い、コミット単位の SHA-256 と CI を確認する。
3. `PR ②: 共通 DB v3・在庫 DB v7 スキーマ` を実装し、旧版移行・rollback を検証する。
4. `PR ③: 共通基盤・保存先・設定・バックアップ登録` を行う。
5. `PR ④: ホスト登録・InventoryRuntime・共通マスタ同期` を完了してから、`PR ⑤: 初回取込・共通マスタ照合・中断復旧` を実装する。
6. `PR ⑥` で配布ビルドと Windows 実機または Sandbox 検証を行う。
7. `PR ⑦` で文書を更新し、統合版が受入済みになった後に移送元を archive する。
