# BM-Phase 7 配布 作業計画

- 作成日: 2026-12-10 ／ 順序変更: 2026-12-11 ／ 状態: 実施中
- 正本: [共通基盤・業務日誌アプリ要件定義](業務日誌アプリ要件定義.md) 3.1 (実行ファイル名・インストーラーの AppId)・3.2 (保存先)・8 章 (BM-Phase 7 への引継ぎ)。PDF の要件は [業務日誌開発計画書](../work_log/業務日誌開発計画書.md) 6 章・7.1 (Q13)。
- 着手条件: [BM-Phase 6](implemented/BM-Phase6_出力作業計画.md) の完了 (済)。[BM-Phase 8](BM-Phase8_メール送付作業計画.md) の完了は条件としない。
- 実施順: 2026-12-11 の利用者の判断により、本フェーズを BM-Phase 8 (メール送付) より先に実施する。メール送付は実装・自動検証まで済んでいるが、製品への搭載 (利用者への公開) と Sandbox での実機検証を BM-Phase 8 へ延期し、自己利用版ではメール送付の画面を無効にする (1.1・3.5)。旧計画で本書の Sandbox 検証に含めていたメール送付・Thunderbird の確認は BM-Phase 8 が引き継ぐ (2.2)。
- 関連: [検針 Phase 5 計画 (一時クローズ)](../meter_reading/フェーズ5_集計・バックアップ・配布計画.md) 7 章・PR-5c-2 (本書が引き継ぐインストーラー・Sandbox 検証)、[第三者ソフトウェア・対応ソース監査手順](../../packaging/LICENSING_AUDIT_PROCEDURE.md) (延期)

## 1. 目的と今回決めた事項

検針と業務日誌を含む統合アプリを `building-manager-mini` として Windows にインストールし、既存の検針アプリ (旧 `meter-reading-mini`) から移行できる状態にする。完了条件は、利用者本人が自分の PC で使うための「自己利用版」インストーラーを、実データのない Windows Sandbox / VM で検証済みにすることとする。第三者への配布・Release 公開は本フェーズの対象外であり、そのための手続きは統合後へ延期する (1.2)。

### 1.1 利用者確認 (2026-12-10)

| 論点 | 決定 |
| --- | --- |
| 延期する範囲 | 第三者配布のためのライセンス監査・第三者通知の整備・対応ソースの最終確認に加え、Release 自動化 (旧 Phase 5 の PR-5c-3 タグ・Release 下書きの自動作成、PR-5c-4 Release 実績確認) も延期する。アプリの統合が進んだ後にまとめて実施する。 |
| インストーラーの位置付け | 自己利用ビルドモードを新設する (`--personal-use`)。第三者への譲渡・Release への添付を禁止と明記し、既存の `--verification-only` (検証用・配布禁止の表示) とは区別する。監査状態 `pending` の間も自己利用ビルドだけは作れる。通常の配布用ビルド (`release`) は引き続き `pending` の間は拒否する。 |
| 旧検針アプリとの関係 | 新しい AppId・新しいインストール先 (`%LOCALAPPDATA%\Programs\building-manager-mini`) とする。旧版が見つかった場合は案内して旧アンインストールを促し、旧版と並存させない。旧版が導入済みの環境 (利用者の PC) からの移行を想定する。 |
| 統合後の初版の版数 | `0.4.0` (検針 0.3.0 からの連番で、業務日誌を加えた初版)。`pyproject.toml` の `version` を更新する。 |
| 統合アプリのアイコン | 利用者が用意した `src/building_manager_mini/assets/building-manager-mini.ico` (元は `images\` に配置、16〜256 px の 10 サイズ、約 88 KB) を統合アプリの exe・インストーラー・ショートカット・ウィンドウに使う (3.1)。アプリ選択画面の各アプリ用画像とは別に扱う (3.6)。 |
| BM-Phase 8 との順序 (2026-12-11) | 本フェーズを先に実施する。メール送付 (Thunderbird 連携) の搭載・Sandbox 検証・インストール版 Thunderbird での確認は BM-Phase 8 へ移す。自己利用版では、メール送付に関する画面の入口を無効にして Thunderbird を起動できないようにする (3.5)。業務日誌 DB は v7 (宛先・テンプレート・送付記録の表を含む) のまま移行し、旧版へのダウングレードには対応しない。 |
| Q13 (PDF 生成手段) | 技術面 (依存のない Sandbox での PDF 生成・外部通信なし・サイズの記録) まで確認して記録する。Q13 の正式決定は第三者配布の手続きと合わせて統合後へ延期し、本フェーズでは「未決」のままにする。 |

### 1.2 本フェーズで行うこと・行わないこと

| 行うこと | 行わないこと (延期。受け皿は 2.2) |
| --- | --- |
| 製品名・exe・ランチャー・ガード・インストーラー・版数の `building-manager-mini` への一括切替 | ライセンスの監査 ([監査手順](../../packaging/LICENSING_AUDIT_PROCEDURE.md) の全項目)、第三者通知・対応ソースの最終確認、`audit_status` の `pending` 解除 |
| 旧版の検出・案内・アンインストール誘導と、旧版との二重起動・更新の競合防止 | Release の作成・公開、タグの作成・push、Release 自動化ワークフロー |
| 自己利用ビルドモード、成果物の許可リスト検査 (業務データを含めない) の更新 | 第三者へ渡す配布物・Authenticode 署名・Release 向けの構成一覧の確定 |
| 統合アプリのアイコン適用 (exe・インストーラー・ショートカット・ウィンドウ)、アプリ選択画面の改良 (3.6) | シフト管理・定期作業記録アプリの同梱 (それぞれの SH-Phase・PW-Phase) |
| メール送付に関する画面の無効化と、無効であることの検証 (3.5) | メール送付の搭載・Thunderbird の検出・作成画面の起動・インストール版 Thunderbird の確認 (BM-Phase 8 へ移行) |
| 依存のない Sandbox での手動検証 (インストール・更新・旧版からの移行・PDF・復元・データ保持) | Q13 の正式決定 |
| 文書 (正本・README) の統合と検証記録 | 開発 PC の既定保存先でのインストール・初回起動 (既存方針どおり禁止) |

## 2. 範囲

### 2.1 現状 (2026-12-10 確認)

- 製品名は `building-manager-mini`、データルートは `%APPDATA%\building-manager-mini`。一方、配布まわりは旧名のままである: [meter_reading_mini.iss](../../packaging/meter_reading_mini.iss) (AppId `E78AA3AE-…`・`AppName` 検針管理 mini・`meter-reading-mini.exe`・インストール先 `Programs\meter-reading-mini`・ガード `%LOCALAPPDATA%\meter-reading-mini\installation.guard`)、[meter_reading_mini.spec](../../packaging/meter_reading_mini.spec) (`name="meter-reading-mini"`・アイコン)、[windows_launcher.cs](../../packaging/windows_launcher.cs) (ガードと内部 exe のパス)、[build_windows.py](../../scripts/build_windows.py)・[build_distribution.py](../../scripts/build_distribution.py) の `APP_NAME`、[verify_windows_exe.ps1](../../scripts/verify_windows_exe.ps1)、ガード実装の `_INSTALLATION_GUARD_APP_NAME` ([building_manager_mini/installation_guard.py](../../src/building_manager_mini/installation_guard.py)・[meter_reading_mini/installation_guard.py](../../src/meter_reading_mini/installation_guard.py))。
- exe の入口は [building_manager_mini/__main__.py](../../src/building_manager_mini/__main__.py) で、WeasyPrint・Pango の DLL・Noto Sans JP・`--diagnose-pdf` 診断は BM-Phase 6 で同梱・検証済み (開発 PC の exe まで)。依存のない環境での確認は未実施。
- 配布の許可リスト・構成一覧は [bundle-files.txt](../../packaging/bundle-files.txt)・[source-files.txt](../../packaging/source-files.txt)・[dependency-sources/manifest.json](../../packaging/dependency-sources/manifest.json) (`audit_status: pending`)。ソース・テストの全モジュールの掲載が検査される。
- 旧検針インストーラーは「検証用」のみで、README 上は Sandbox での実インストール実績がない (利用者は自分の PC などに導入済みと回答)。旧版の DB は初回の検針選択時に新保存先へ複写する経路 ([要件定義 3.2](業務日誌アプリ要件定義.md)) が実装済みで、本フェーズは実際のインストーラー経由でそれを確認する。
- BM-Phase 8 (メール送付) は DB v7・送付 Service・Thunderbird 連携・画面が `main` に実装済みで、自動検証と必須 CI も成功している (PR #134〜#137)。未完了は、製品 exe とインストール版 Thunderbird での Sandbox 実機検証、別プロファイル起動中の拒否の実機確認、正本への統合である。これらが未了のため、本フェーズの自己利用版ではメール送付の画面を無効にする (3.5)。
- 2026-12-16 ([SH-Phase5 U6](../shift/SH-Phase5_日報連携作業計画.md)): SH-Phase5 PR② の変更を含む Windows 開発 exe を一時保存先で検証した。[verify_windows_exe.ps1](../../scripts/verify_windows_exe.ps1) の全シナリオが成功し、業務日誌 DB v7 の起動時 v8 移行と移行前 v7 自動保全 ZIP を確認した。これは開発 PC 上の exe 自動検証であり、本書 PR ⑥の Sandbox / VM 手動検証を代替しない。Sandbox 検証用ビルドには SH-Phase5 PR② の DB v8・配布資産の変更を反映する。PR②の必須 CI は未確認。

### 2.2 延期事項と受け皿

延期は完了扱いにしない。下記は統合後の「配布フェーズ (仮称)」へ引き継ぎ、本書の完了記録に未完了として明記する。

| 延期事項 | 元の記載 | 本フェーズでの扱い |
| --- | --- | --- |
| ライセンス・対応ソース・第三者通知の全件監査 (libffi・pydantic-core・Rust・Qt・Microsoft 製コンポーネント・WeasyPrint・Pango 系 DLL・フォント) | 検針 Phase 5 PR-5c-2、BM-Phase 6 2.2 | 変更しない。`audit_status` は `pending` のまま。自己利用版は第三者へ渡さない |
| メール送付の搭載と実機検証 (インストール版 Thunderbird・既定プロファイル・架空アカウントでの検出・プロファイル特定・ID の一致確認・添付・本文・未起動 / 起動中・別プロファイル起動中の拒否、配布物の第三者通知に追加依存がないことの確認) | BM-Phase 8 2.3 (旧計画では本書の Sandbox 検証に含めていた) | BM-Phase 8 へ移行 (同書 2.3・PR ⑥)。本書では画面の無効化 (3.5) と、無効時に Thunderbird へ到達できないことの確認だけを行う |
| Release 自動化・タグ・Release 実績確認 | 検針 Phase 5 PR-5c-3・5c-4 | 実施しない。`v0.4.0` のタグも切らない |
| Q13 の正式決定 | 業務日誌開発計画書 7.1 | 技術面の記録まで。「未決」を維持 |
| 配布一式のサイズ記録のうち Release 向けの整理 | BM-Phase 6 2.2 | 自己利用版のインストーラー・展開後サイズだけ記録 |

## 3. 設計方針

### 3.1 名称・パスの一括切替

一つの切替として扱い、部分適用のまま Sandbox 検証へ進まない (要件定義 8 章「BM-Phase 7 への引継ぎ」)。

| 項目 | 旧 | 新 |
| --- | --- | --- |
| 実行ファイル (ランチャー・内部 exe) | `meter-reading-mini.exe` / `app\meter-reading-mini.exe` | `building-manager-mini.exe` / `app\building-manager-mini.exe` |
| 表示名 (`AppName`・ショートカット) | 検針管理 mini | 建物管理 mini (ウィンドウタイトルと同じ) |
| AppId | `{E78AA3AE-60B5-47C4-9EFA-32AE6BDF0C44}` | 新しい GUID (旧 AppId は「旧版検出」専用の定数として保持) |
| インストール先 | `%LOCALAPPDATA%\Programs\meter-reading-mini` | `%LOCALAPPDATA%\Programs\building-manager-mini` |
| ガード | `%LOCALAPPDATA%\meter-reading-mini\installation.guard` | `%LOCALAPPDATA%\building-manager-mini\installation.guard` (インストーラー専用の定数。共通基盤の `APP_NAME` から導かない既存方針を維持し、データルート `%APPDATA%\building-manager-mini` とも別) |
| ビルド成果物 | `meter-reading-mini-<版>[-verification]-<ID>` | `building-manager-mini-<版>-<種別>-<ID>` (種別: `verification`・`personal-use`・`release`) |
| spec・iss | `meter_reading_mini.spec`・`.iss` | `building_manager_mini.spec`・`.iss` (`git mv`。検証用と自己利用で別スクリプトを並存させず、`/D` で切り替える既存方式を維持) |
| 版数 | 0.3.0 | 0.4.0 |
| アイコン | `meter_reading_mini/assets/meter-reading-mini.ico` | `building_manager_mini/assets/building-manager-mini.ico` (利用者提供の ico を適用・同梱) |

- 検針アプリ側の旧ガード実装 (`meter_reading_mini/installation_guard.py`) は、検針単独の exe を作らなくなるため新定数に追随するか、共通基盤の実装に一本化して削除する。どちらにするかは PR ① で依存方向テスト (共通基盤は検針に依存しない) に照らして決める。
- Qt のウィンドウ・タスクバーのアイコンにも同じアイコンを使う。ただし `building_manager_mini` から他アプリへは依存させない。

### 3.2 旧版との共存防止と移行

- 旧版の検出: Inno Setup の `[Code]` で HKCU の `Software\Microsoft\Windows\CurrentVersion\Uninstall\{旧 AppId}_is1` の有無と `UninstallString` を読む (HKLM は参照しない。旧インストーラーはユーザー単位)。
- 旧版が見つかったとき: 「旧『検針管理 mini』が導入されています。データは削除されず、新しいアプリが初回の検針選択時に旧 DB を複写して引き継ぎます。旧版をアンインストールしてから続けます」と案内し、「はい」で旧アンインストーラーを起動して終了を待つ。完了後に再度旧キーを確認し、残っていれば新規インストールを中止する。利用者が「いいえ」を選んでも中止する (並存はさせない)。旧版のデータ・バックアップ・ログは削除しない (旧アンインストーラーの既存仕様)。
- 二重ガードの順序 (デッドロック回避): ① `InitializeSetup` で旧ガード (`%LOCALAPPDATA%\meter-reading-mini\installation.guard`) を排他で一瞬だけ取得して即解放し、旧版が実行中なら中止する。② 続けて新ガードを排他取得し、インストール終了まで保持する。③ 旧アンインストーラーは自分で旧ガードを排他取得するため、新インストーラーは旧ガードを保持したまま旧アンインストーラーを起動しない。① の確認から旧アンインストール開始までの短い隙間は、旧アンインストーラー自身の排他取得が拒否することで補う。
- 新ランチャー・アプリは新ガードだけを共有取得する (旧ガードは参照しない)。旧 exe は新インストーラーのインストール先にない。
- 旧版のインストール先・ショートカットは旧アンインストーラーが削除する。旧ガードのファイルは残してよい (空ファイルでデータを含まない)。
- 旧版を使う必要が出た場合の戻し方は、旧バックアップ・旧 DB が変更されないことを根拠に README へ記載する (新版から旧版への DB のダウングレードには対応しない)。

### 3.3 ビルドモード

| モード | 目的 | 監査 `pending` での可否 | インストーラー表示 | Release への添付 |
| --- | --- | --- | --- | --- |
| `--verification-only` | 開発・自動検証用 | 可 | 「検証用」 | 不可 |
| `--personal-use` (新設) | 利用者本人の PC で実際に使う | 可 | 「自己利用版・第三者への譲渡禁止」 | 不可 |
| 指定なし (`release`) | 第三者配布 | 拒否 (`pending` の間) | なし | 延期 |

- `--personal-use` の成果物は、インストーラー・ソース ZIP・構成一覧・`SHA256SUMS.txt` を既存どおり出力し、構成一覧 (`manifest.json`) の `build_type` を `personal-use` とする。ファイル名・ウィザード・`AppVerName`・構成一覧のいずれにも検証用の表示と区別できる表記を入れる。インストーラーの開始画面に「第三者へ渡さない」旨を表示する。
- 旧成果物の混入拒否・未完了マーカー・新しい出力先・業務データの混入検査は既存の仕組みを共用する。`--personal-use` と `--verification-only` の同時指定と、`release` へのフォールバックは拒否する。
- 自己利用版でも、ビルド時に Qt・SQLite・OpenSSL・Python の版検査は維持する (監査の代替ではなく再現性のため)。

### 3.4 検証の種類

| 種類 | 場所 | 内容 |
| --- | --- | --- |
| 自動 (Python) | 開発 PC・CI | 名称・パス・ガード・ビルドモード・許可リスト・旧版検出ロジック (`[Code]` に書けない部分は定数・スクリプトの静的検査) |
| 自動 (exe) | 開発 PC (一時保存先) | `verify_windows_exe.ps1` を新名称に更新して実行。既定保存先・インストールは使わない |
| 手動 (Sandbox / VM) | 依存のない Windows 10/11 x64 (ネットワーク無効) | 4 章の PR ⑥ の手順。成功するまで自己利用版の導入を完了扱いにしない |
| 実環境への導入 | 利用者の PC | 利用者自身が行う。Sandbox の全項目成功後、README の手順 (事前のデータ複製・旧版アンインストール・初回起動) に従う。Copilot は実環境でインストール・初回起動を行わない |

### 3.5 メール送付に関する画面の無効化

BM-Phase 8 の実機検証が未了のため、自己利用版ではメール送付に到達できないようにする。有効化は BM-Phase 8 が行う。

- 無効にする入口: 編集ダイアログの「メール送付」、業務日誌画面の「メール送付履歴 (未確認 N)」、日誌一覧・編集ダイアログの「送付済み」表示、業務日誌設定の「メール送付の設定」「Thunderbird の設定」。
- 方式: 組立層 ([runtime.py](../../src/work_log_mini/runtime.py)) の単一の切替 (ソース上の定数) で、`MailService`・`ThunderbirdComposer` を生成・注入しない。画面側はメール送付サービスが未設定のとき入口を出さない (現状の挙動を確認し、出してしまう箇所は直す)。環境変数・設定ファイル等の実行時の有効化手段は設けず、誤って有効にできないようにする。既定は無効とする。
- 維持するもの: 業務日誌 DB v7 のスキーマ・移行・Repository・候補検査、一括バックアップ・復元 (v7 の ZIP を含む)、`mail_compose/` と BM-Phase 8 の既存の自動テスト。DB は旧版へ戻せないため v7 は無効時も使う。送付記録は作られないため、日誌一覧の通常の「出力済み」判定は従来と変わらない。
- 無効時に Thunderbird の検出・`prefs.js` の読取・`subprocess` による起動が行われないこと (呼び出されないこと) を、テストと Sandbox の確認で保証する。
- BM-Phase 8 は切替を有効にして実機検証し、有効化する版・手順を決める。本フェーズで有効・無効の両方をテストできる形にしておく (既存のメール関連テストは有効化した状態で実行する)。

### 3.6 アプリ選択画面

- 検針・業務日誌をそれぞれ画像と名前のタイルで表示し、クリックまたはキーボードで開く。前回選択したアプリを示し、共通設定・バックアップ / 復元への入口は維持する。共通基盤から各アプリ実装へ依存せず、アプリ登録情報から画像を指定する。
- 選択画面のウィンドウは内容に応じた固定サイズとする。アプリ画面から戻る際は最大化・全画面を解除し、選択画面を中央に表示する。アプリを再度開くと直前のアプリ画面のサイズ・最大化 / 全画面状態を復元する。
- 選択画面の仮画像 `meter-reading.png`・`work-log.png` は `src/building_manager_mini/assets/` に置き、そこから読み込んで同梱する。差し替え時は同フォルダーの画像を更新し、配布物も再ビルドする。画像を読み込めない場合は名前のみ表示する。
- 統合アプリ用の `src/building_manager_mini/assets/building-manager-mini.ico` は上記 PNG とは別であり、PR ① で exe・インストーラー・ショートカット・ウィンドウ・タスクバーに適用する。

## 4. PR 分割とタスク

依存: ① → ② → ③ → ④ → ⑤ → ⑥ → ⑦。各 PR は `feature/bm-phase7-<内容>` ブランチ・必須 CI 成功後に merge し、`main` を常にテスト成功状態に保つ。③ (メール送付の無効化) は ④ の自己利用ビルドの実ビルドより前に完了させる。文書の統合・凍結 `git mv` は ⑦ で行う。

### PR ① 名称・アイコン・版数の切替

- [x] 着手前: 着手条件 (BM-Phase 6 の完了) を確認し、本書の状態を「実施中」に更新する。BM-Phase 8 の状態 (実装済み・搭載と実機検証は延期) は変更しない。
- [x] `src/building_manager_mini/assets/building-manager-mini.ico` をスクリプト・README から参照し、exe・インストーラー・ショートカット・ウィンドウ・タスクバーに適用する。10 サイズが 16〜256 px で含まれることをテストする (Pillow は既存依存)。
- [x] 3.6 のアプリ選択画面・固定サイズ・アプリ画面の状態復元を確認する。タイルの操作、前回選択、設定・バックアップへの入口、画像の読込と未読込時の表示、最大化・全画面からの切替をテストする。
- [x] `src/building_manager_mini/assets/` の選択画面用 PNG の仮画像を確認し、差し替え素材がないため既存画像を採用する。PyInstaller とソース / バンドル許可リストへの同梱、配布物からの読込、差し替え手順を確認する。
- [x] `pyproject.toml` の版を 0.4.0 にし、`uv lock` で `uv.lock` を更新する (依存の変更ではないため差分が版だけであることを確認)。README・正本の「v0.3.0」記述のうち製品版数を指すものを更新する。検針アプリ単独の改修履歴 (v0.2.x・v0.3.0 の確認記録) は変更しない。
- [x] 3.1 の表のとおり spec・iss を `git mv` し、`name`・`icon`・exe 名・ランチャーの内部 exe パス・ガード定数・`APP_NAME`・ビルド出力名・`verify_windows_exe.ps1`・[packaging/bundle-files.txt](../../packaging/bundle-files.txt)・[packaging/source-files.txt](../../packaging/source-files.txt) (新規・移動したテストを含む。各ファイルが許可リストに載ることを `test_distribution_build.py` が検査する) を一括で更新する。
- [x] ガード実装の整理 (3.1)。依存方向・PySide6 非依存・契約の独立性テストを更新する。ガードの保存先が `BUILDING_MANAGER_MINI_DATA_DIR` と独立であること、旧パスを参照しないことをテストする。
- [x] 検査: Ruff・format・Pyright、対象テストの後に全体。Windows exe の一時保存先での自動検証 (`verify_windows_exe.ps1`) が新名称で成功すること。

### PR ② インストーラー: AppId・旧版の検出と移行誘導

- [x] 新しい AppId・新しいインストール先・表示名・ショートカット (アプリ・ライセンス・第三者通知・対応ソース) を iss に反映する。インストール先は固定のユーザー専用フォルダーとする既存の検査を新パスで維持する。
- [x] 3.2 の旧版検出・案内・旧アンインストール誘導・二重ガードを `[Code]` に実装する。旧版が実行中・旧アンインストール失敗・並存拒否では理由を表示してインストールを中止し、Inno Setup の初期化失敗コード `1` を返す。
- [x] iss の静的検査テスト (AppId が旧と異なる・旧 AppId の定数が検出用だけに使われる・ガードパスが `windows_launcher.cs` とアプリ側定数と一致する・二重ガードの順序・アンインストールで DB・バックアップ・ログを削除しない) を追加する。Inno Setup 6.7.3 のコンパイルが成功すること。
- [ ] 実際のインストーラー・アンインストーラーでの競合拒否と旧版案内の挙動は ⑥ の Sandbox で確認する (ここでは自動検査まで)。

### PR ③ メール送付に関する画面の無効化

- [x] 3.5 のとおり、組立層の単一の切替 (既定は無効) でメール送付に関する入口 (編集ダイアログの「メール送付」・「メール送付履歴 (未確認 N)」・「送付済み」表示・「メール送付の設定」「Thunderbird の設定」) を出さず、`MailService`・`ThunderbirdComposer` を生成・注入しない。画面側が未設定のサービスで入口を出す箇所があれば直す。
- [x] UI・組立のテストで、無効時に各入口が表示されないこと、Thunderbird の検出・`prefs.js` の読取・`subprocess` の起動が呼ばれないこと、DB v7 の移行・バックアップ・復元・通常の出力済み判定が従来どおり動くことを確認する。既存のメール関連テスト (BM-Phase 8) は有効化した状態で引き続き成功すること。
- [x] [test_architecture.py](../../tests/work_log_mini/test_architecture.py) の境界検査 (`subprocess`・`winreg` が `mail_compose/` だけにある等) が変わらないこと、`mail_compose/` の 90% カバレッジゲートが維持されることを確認する。
- [x] README・BM-Phase 8 計画書の状態表記を「実装済み・自己利用版では無効 (有効化は BM-Phase 8 で実機検証後)」に整合させる。
- [x] 検査: Ruff・format・Pyright、対象テストの後に全体。
  - 実施済み: `uv run ruff check`・`uv run ruff format --check`・`uv run pyright` はすべて成功。対象のメールサービス・ランタイムテスト 89 件が成功。
  - 実施済み: `uv run pytest --cov` は 3480 件成功、Windows で利用できない `time.tzset()` のテスト 1 件をスキップ。総合カバレッジ 91%、`mail_compose/` は 96% で、確認した 90% ゲートを満たした。

### PR ④ 自己利用ビルドモード

- [x] `scripts/build_distribution.py` に `--personal-use` を追加する (3.3)。`build_type`・出力名・iss の `/D` 定義・開始画面・`AppVerName`・構成一覧・README の説明を更新する。排他指定・`pending` 中の `release` 拒否・旧成果物混入拒否・業務データ混入検査が自己利用版でも働くことをテストする。
- [x] 成果物の許可リストに新アイコン・新 exe 名・ランチャーが反映済みであることと、バンドル許可リストに旧 exe 名が残っていないことを検査する。
- [x] 実ビルド: `uv run --locked python scripts\build_distribution.py --personal-use` を新しい出力先で実行し、成功・SHA256・`build_type` を確認する。`--verification-only` も引き続き成功すること。メール送付の切替が無効のソースからビルドしたことを記録する。
  - 2026-12-11、Python 3.13.12 (`20260211`) の隔離環境で両モードをビルドし、`SHA256SUMS.txt` の全項目と構成一覧の `build_type` (`personal-use` / `local-verification`) を照合した。両ソース ZIP の `MAIL_FEATURE_ENABLED = False` と構成一覧のハッシュも確認した。
  - 自己利用版 setup SHA256: `d6689f0065e3011d2f9f0c7638c603e9a2d94b784ca464e4de65af83be195b11`。検証用 setup SHA256: `efd8756ba795f7404e031671c1648b19bcc0c30ac3533089b587973336e60307`。いずれも監査・Sandbox 検証は `pending` のまま。
  - ビルド元には同時作業中の未コミット文書変更を含む。ビルド中のソース変更で 1 回中止した後、変更のない状態で再ビルドした。これらの成果物は PR のコミットからの再現実績ではない。

### PR ⑤ exe の自動検証の更新と PDF の準備

- [x] [verify_windows_exe.ps1](../../scripts/verify_windows_exe.ps1) を新 exe 名・新ガードで更新する。既存の検証 (起動・DB パス・二重起動・集計・シート出力・バックアップ・復元・タイムゾーン・日次 / 月次 PDF 診断) が新名称で成功することを確認する。メール送付が無効の exe で、業務日誌 v6 → v7 の起動時移行と Phase 6 相当の ZIP の復元が成功することも含める。
  - 2026-12-11、Windows 11 x64・Python 3.13.13 の開発環境で新規ビルドし、一時保存先で全シナリオが成功した。exe SHA256: `c7c3bc5837d989072a761d9e9895b49cd7893d00ce4626587678ad4f5667dc73`。メール入口の非表示・新ガード・日次 / 月次 PDF の生成と失敗詳細も確認した。
- [x] Sandbox の手動手順用に、合成データ作成スクリプト ([create_manual_test_data.py](../../scripts/create_manual_test_data.py)・[create_work_log_photo_test_data.py](../../scripts/create_work_log_photo_test_data.py)) が Sandbox へ持ち込める形で使えるか確認し、必要なら Sandbox 向けの手順 (持ち込むファイル一覧・業務データを含めないこと) を整える。旧 v0.3.0 の検証用インストーラーは、該当コミットから `--verification-only` で再ビルドするか既存の出力を使う手順を README に書く (旧インストーラーは配布禁止の検証用であり、Sandbox 内にだけ置く)。
  - 旧コミット `c53365d86ac5b081aebea6a442361d9bdd2e9204` の隔離コピーから合成 DB v6 を作成し、整合性を確認した (現行 Python 環境を使用。旧インストーラーの再ビルドは未実施)。写真用データは SQLite の副ファイルが残ったため、README のバックアップ API による持ち込み用スナップショット生成を実行し、両 DB の整合性と合成画像 3 点を確認した。
- [ ] PDF の診断 (`--diagnose-pdf`) の失敗詳細が、Sandbox で `console=False` の exe でも読み取れることを確認する。
  - 開発 PC の新しい `console=False` exe と、コンパイルした製品用ランチャー経由では、出力先をディレクトリにした失敗時の終了コード 1 と UTF-8 詳細ファイルを確認した。Sandbox のインストール版での確認は未実施で、⑥ で行う。

### PR ⑥ Sandbox / VM の手動検証と記録

実データのない Windows 10 / 11 x64 の Sandbox または VM で行う。全項目でネットワークを無効にする (ビルド・取得を伴う項目だけ再接続し、結果と理由を記録する)。結果は環境・Windows 版・インストーラーの版と SHA256・確認日時・不具合とともに、本書の検証記録へ残す。

- [ ] 成果物の SHA256 を `Get-FileHash` で `SHA256SUMS.txt` と照合する。
- [ ] 新規インストール: ショートカットから起動し、ユーザー単位のインストール先・既定のデータルート・ガードの位置・アプリ選択画面の表示・タスクバー / ショートカットのアイコンを確認する。検針・業務日誌の両アプリを選べる。
- [ ] アプリ選択画面: 各アプリの画像と名前、共通設定・バックアップ / 復元への入口、固定サイズを確認する。各アプリを最大化・全画面表示してから選択画面へ戻り、通常の固定サイズ表示と再選択時の状態復元を確認する。
- [ ] 旧版からの移行 (主検証): 旧 v0.3.0 検証用インストーラーを入れ、合成データを登録してバックアップを取る → 新インストーラーを実行し、旧版の検出・案内・旧アンインストールの誘導・完了確認を確認する。「いいえ」「旧アンインストール失敗」「旧版が実行中」では新規インストールが中止され、プロセスの強制終了がないこと。移行後、初回の検針選択で旧 DB が複写され、旧 DB・旧バックアップが変更されていないこと (ハッシュ)、担当者・集計・結果が引き継がれていることを確認する。
- [ ] 競合: 新アプリの起動中に同版インストーラー・アンインストーラーが拒否される。旧アプリの起動中に新インストーラーが拒否される。いずれもデータが保持される。
- [ ] 更新: 同版再インストール、異版更新 (版数を変えた別の隔離ソースコピーから作る。業務日誌 DB の移行を含む場合はそれも確認)。更新後のデータ保持。
- [ ] 業務日誌: 日誌の登録・写真・天気 (ネットワーク無効時の失敗の表示と手入力)・日次 HTML / PDF・月次 PDF・出力履歴が、依存 (Pango・MSYS2・フォント) を入れていない環境で動くこと。PDF の生成時間・ファイルサイズ・外部通信がないこと (ネットワーク無効での成功と、`--diagnose-pdf` の結果) を記録する (Q13 の技術面)。
- [ ] メール送付が無効であること (BM-Phase 8 へ移行した確認の代わり): 編集ダイアログ・業務日誌画面・業務日誌設定にメール送付・Thunderbird の入口がなく、Thunderbird を導入していない環境で日誌の登録・出力・バックアップ・復元が影響を受けないこと。Thunderbird の動作確認は行わない (BM-Phase 8)。
- [ ] バックアップ・復元: インストール後に 3 DB の一括バックアップを作成し復元して、保全 ZIP・別プロセスへの再起動・復元後のデータと保存先 (引継ぎ) を確認する。旧検針 DB (v6 以前) の単体復元も 1 件確認する。
- [ ] アンインストール: DB・バックアップ・ログ・`ui_settings.json` が残ることを確認する。再インストール後にデータが再利用される。
- [ ] 配布一式のサイズ (インストーラー・展開後) を記録する。
- [ ] 不具合があれば原因を修正する PR を挟み、該当項目を再確認する。全項目が成功するまで ⑦ に進まない。

### PR ⑦ 文書の統合・完了記録

- [ ] [要件定義](業務日誌アプリ要件定義.md) 3.1 (実行ファイル名・AppId のチェック)・8 章 (BM-Phase 7 の行と引継ぎ、実施順)・[業務日誌開発計画書](../work_log/業務日誌開発計画書.md) 7.1 (Q13: 技術面の確認結果と、正式決定の延期)・[README](../../README.md) (名称・インストール先・ガード・ビルド手順・自己利用版の位置付け・メール送付が無効であること・旧版からの移行・戻し方・実環境への導入手順・Sandbox の確認項目と結果) を更新する。検針 Phase 5 計画は凍結のまま変更せず、README に「配布の延期事項 (2.2)」を明記する。
- [ ] 延期事項 (2.2) を、本書の完了記録・README・要件定義 8 章に未完了として残す。「完了」と記録するのは自己利用版の Sandbox 検証までで、配布可能になったこと・メール送付を利用できることは記録しない。
- [ ] [BM-Phase 8](BM-Phase8_メール送付作業計画.md) の着手条件が満たされたこと (本フェーズの完了) と、同書へ移行した確認項目の受け皿 (同書 2.3・PR ⑥) を確認する。
- [ ] 本書のチェック・検証記録を確認し、完了 (凍結) として `docs/building_manager/implemented/` へ `git mv` する。相対リンクを修正する。完了記録 PR の必須 CI と merge は PR 上で確認する。

## 5. テスト・検証

- [ ] Windows: `uv run ruff check`・`uv run ruff format --check`・`uv run pyright`・`uv run pytest --cov`。Ubuntu: 必須 CI (`QT_QPA_PLATFORM=offscreen`)。Windows ローカルでは offscreen を指定しない。
- [ ] `core/`・`db/` の行 coverage 90% 以上の維持 (本フェーズは主に配布資産・スクリプトのため、変更対象に対応する最小のテストを先に実行する)。必須チェック名 `test (windows-latest)`・`test (ubuntu-latest)` は変更しない。
- [ ] 配布の検査 ([test_distribution_build.py](../../tests/meter_reading_mini/test_distribution_build.py) 等): 旧名の残存なし (旧版検出定数を除く)・許可リスト・ビルドモード・`pending` の `release` 拒否・ガードパスの三者一致 (iss・ランチャー・アプリ)。
- [ ] 検証は一時保存先 (`BUILDING_MANAGER_MINI_DATA_DIR`) で行い、開発 PC の既定保存先・実データを使わない。実インストールは Sandbox / VM だけで行う。
- [ ] 実行した検査と未実施・失敗理由を区別して記録する。延期事項を成功・完了と報告しない。

## 6. 完了条件

- 自己利用版インストーラーが新名称・新 AppId・新アイコンでビルドでき、Sandbox / VM で 4 章 PR ⑥ の全項目が成功している。
- 自己利用版でメール送付・Thunderbird に関する入口が無効で、Thunderbird を起動する経路に到達できない (3.5)。
- 旧版が導入された環境から、旧版の検出・案内・アンインストールを経て移行でき、旧 DB・旧バックアップが変更されない。旧版との並存・二重起動・更新競合が拒否される。
- Windows / Ubuntu の必須 CI が成功し、正本・README・検証記録が更新され、本書が `implemented/` へ凍結移動されている。
- 延期事項 (2.2: ライセンス・第三者通知・対応ソースの監査、Release 自動化、Q13 の正式決定、メール送付の搭載と実機検証) が未完了として明記され、第三者への配布が行われていない。

## 7. リスクと留意点

- 旧アンインストールの失敗・キャンセル: 並存させない方針のため、新規インストールは中止となる。利用者が旧版を手動で削除して再実行できるよう、案内文に手順を含める。
- 旧ガードと新ガードの二重取得は順序を誤るとデッドロックする (3.2)。自動検査と Sandbox の両方で確認する。
- 自己利用版は監査未了のバイナリである。第三者へ渡さない・Release に添付しない・タグを切らないことを、ビルドの表示・README・完了記録に残す。
- 自己利用版の業務日誌 DB は v7 へ移行され、旧版へ戻せない。メール送付は無効でも v7 の表は存在し、BM-Phase 8 の有効化後も同じ DB を引き続き使う。
- メール送付の無効化は、画面の入口と組立層の注入を止める方式であり、v7 のコードは同梱される。実機未検証の Thunderbird 連携を実データで動かさないため、実行時に有効化できる手段を設けない (3.5)。
- 将来のシフト管理・定期作業記録アプリの統合時に、同じインストーラー・ガード・名称を再利用する。今回の名称は統合後の製品名 `building-manager-mini` と同じため、再度の切替は不要の想定である。
