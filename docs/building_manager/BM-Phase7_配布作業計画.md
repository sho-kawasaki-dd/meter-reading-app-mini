# BM-Phase 7 配布 作業計画

- 作成日: 2026-12-10 ／ 状態: 計画 (未着手。着手条件は下記)
- 正本: [共通基盤・業務日誌アプリ要件定義](業務日誌アプリ要件定義.md) 3.1 (実行ファイル名・インストーラーの AppId)・3.2 (保存先)・8 章 (BM-Phase 7 への引継ぎ)。PDF の要件は [業務日誌開発計画書](../work_log/業務日誌開発計画書.md) 6 章・7.1 (Q13)。
- 着手条件: [BM-Phase 6](implemented/BM-Phase6_出力作業計画.md) の完了 (済) と、[BM-Phase 8](BM-Phase8_メール送付作業計画.md) の実装・自動検証・ネットワーク無効 Sandbox での製品画面確認の完了。BM-Phase 8 が Phase 7 へ引き継いだ確認 (2.3) は本書の Sandbox 検証に含める。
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
| アイコン | 利用者が用意した `images\building-manager-mini.ico` (16〜256 px の 10 サイズ、約 88 KB。未コミット) を使う。 |
| Q13 (PDF 生成手段) | 技術面 (依存のない Sandbox での PDF 生成・外部通信なし・サイズの記録) まで確認して記録する。Q13 の正式決定は第三者配布の手続きと合わせて統合後へ延期し、本フェーズでは「未決」のままにする。 |

### 1.2 本フェーズで行うこと・行わないこと

| 行うこと | 行わないこと (延期。受け皿は 2.2) |
| --- | --- |
| 製品名・exe・ランチャー・ガード・インストーラー・版数の `building-manager-mini` への一括切替 | ライセンスの監査 ([監査手順](../../packaging/LICENSING_AUDIT_PROCEDURE.md) の全項目)、第三者通知・対応ソースの最終確認、`audit_status` の `pending` 解除 |
| 旧版の検出・案内・アンインストール誘導と、旧版との二重起動・更新の競合防止 | Release の作成・公開、タグの作成・push、Release 自動化ワークフロー |
| 自己利用ビルドモード、成果物の許可リスト検査 (業務データを含めない) の更新 | 第三者へ渡す配布物・Authenticode 署名・Release 向けの構成一覧の確定 |
| アイコンの適用 (exe・インストーラー・ショートカット・ウィンドウ) | シフト管理・定期作業記録アプリの同梱 (それぞれの SH-Phase・PW-Phase) |
| 依存のない Sandbox での手動検証 (インストール・更新・旧版からの移行・PDF・Thunderbird・復元・データ保持) | Q13 の正式決定 |
| 文書 (正本・README) の統合と検証記録 | 開発 PC の既定保存先でのインストール・初回起動 (既存方針どおり禁止) |

## 2. 範囲

### 2.1 現状 (2026-12-10 確認)

- 製品名は `building-manager-mini`、データルートは `%APPDATA%\building-manager-mini`。一方、配布まわりは旧名のままである: [meter_reading_mini.iss](../../packaging/meter_reading_mini.iss) (AppId `E78AA3AE-…`・`AppName` 検針管理 mini・`meter-reading-mini.exe`・インストール先 `Programs\meter-reading-mini`・ガード `%LOCALAPPDATA%\meter-reading-mini\installation.guard`)、[meter_reading_mini.spec](../../packaging/meter_reading_mini.spec) (`name="meter-reading-mini"`・アイコン)、[windows_launcher.cs](../../packaging/windows_launcher.cs) (ガードと内部 exe のパス)、[build_windows.py](../../scripts/build_windows.py)・[build_distribution.py](../../scripts/build_distribution.py) の `APP_NAME`、[verify_windows_exe.ps1](../../scripts/verify_windows_exe.ps1)、ガード実装の `_INSTALLATION_GUARD_APP_NAME` ([building_manager_mini/installation_guard.py](../../src/building_manager_mini/installation_guard.py)・[meter_reading_mini/installation_guard.py](../../src/meter_reading_mini/installation_guard.py))。
- exe の入口は [building_manager_mini/__main__.py](../../src/building_manager_mini/__main__.py) で、WeasyPrint・Pango の DLL・Noto Sans JP・`--diagnose-pdf` 診断は BM-Phase 6 で同梱・検証済み (開発 PC の exe まで)。依存のない環境での確認は未実施。
- 配布の許可リスト・構成一覧は [bundle-files.txt](../../packaging/bundle-files.txt)・[source-files.txt](../../packaging/source-files.txt)・[dependency-sources/manifest.json](../../packaging/dependency-sources/manifest.json) (`audit_status: pending`)。ソース・テストの全モジュールの掲載が検査される。
- 旧検針インストーラーは「検証用」のみで、README 上は Sandbox での実インストール実績がない (利用者は自分の PC などに導入済みと回答)。旧版の DB は初回の検針選択時に新保存先へ複写する経路 ([要件定義 3.2](業務日誌アプリ要件定義.md)) が実装済みで、本フェーズは実際のインストーラー経由でそれを確認する。

### 2.2 延期事項と受け皿

延期は完了扱いにしない。下記は統合後の「配布フェーズ (仮称)」へ引き継ぎ、本書の完了記録に未完了として明記する。

| 延期事項 | 元の記載 | 本フェーズでの扱い |
| --- | --- | --- |
| ライセンス・対応ソース・第三者通知の全件監査 (libffi・pydantic-core・Rust・Qt・Microsoft 製コンポーネント・WeasyPrint・Pango 系 DLL・フォント) | 検針 Phase 5 PR-5c-2、BM-Phase 6 2.2、BM-Phase 8 2.3 | 変更しない。`audit_status` は `pending` のまま。自己利用版は第三者へ渡さない |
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
| アイコン | `meter_reading_mini/assets/meter-reading-mini.ico` | `building_manager_mini/assets/building-manager-mini.ico` (利用者提供の ico を `images\` から移動・コミット) |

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
| 手動 (Sandbox / VM) | 依存のない Windows 10/11 x64 (ネットワーク無効が基本) | 4 章の PR ⑤ の手順。成功するまで自己利用版の導入を完了扱いにしない |
| 実環境への導入 | 利用者の PC | 利用者自身が行う。Sandbox の全項目成功後、README の手順 (事前のデータ複製・旧版アンインストール・初回起動) に従う。Copilot は実環境でインストール・初回起動を行わない |

## 4. PR 分割とタスク

依存: ① → ② → ③ → ④ → ⑤ → ⑥。各 PR は `feature/bm-phase7-<内容>` ブランチ・必須 CI 成功後に merge し、`main` を常にテスト成功状態に保つ。文書の統合・凍結 `git mv` は ⑥ で行う。

### PR ① 名称・アイコン・版数の切替

- [ ] 着手前: BM-Phase 8 の完了 (2.3 の引継ぎ以外) を確認し、本書の状態を更新する。
- [ ] `images\building-manager-mini.ico` を `src/building_manager_mini/assets/` へ移し、スクリプト・README から参照する。ウィンドウ・タスクバーのアイコンを設定する。10 サイズが 16〜256 px で含まれることをテストする (Pillow は既存依存)。
- [ ] `pyproject.toml` の版を 0.4.0 にし、`uv lock` で `uv.lock` を更新する (依存の変更ではないため差分が版だけであることを確認)。README・正本の「v0.3.0」記述のうち製品版数を指すものを更新する。検針アプリ単独の改修履歴 (v0.2.x・v0.3.0 の確認記録) は変更しない。
- [ ] 3.1 の表のとおり spec・iss を `git mv` し、`name`・`icon`・exe 名・ランチャーの内部 exe パス・ガード定数・`APP_NAME`・ビルド出力名・`verify_windows_exe.ps1`・[packaging/bundle-files.txt](../../packaging/bundle-files.txt)・[packaging/source-files.txt](../../packaging/source-files.txt) (新規・移動したテストを含む。各ファイルが許可リストに載ることを `test_distribution_build.py` が検査する) を一括で更新する。
- [ ] ガード実装の整理 (3.1)。依存方向・PySide6 非依存・契約の独立性テストを更新する。ガードの保存先が `BUILDING_MANAGER_MINI_DATA_DIR` と独立であること、旧パスを参照しないことをテストする。
- [ ] 検査: Ruff・format・Pyright、対象テストの後に全体。Windows exe の一時保存先での自動検証 (`verify_windows_exe.ps1`) が新名称で成功すること。

### PR ② インストーラー: AppId・旧版の検出と移行誘導

- [ ] 新しい AppId・新しいインストール先・表示名・ショートカット (アプリ・ライセンス・第三者通知・対応ソース) を iss に反映する。インストール先は固定のユーザー専用フォルダーとする既存の検査を新パスで維持する。
- [ ] 3.2 の旧版検出・案内・旧アンインストール誘導・二重ガードを `[Code]` に実装する。中止時のメッセージ (実行中の旧版・旧アンインストール失敗・並存拒否) と終了コードを定める。
- [ ] iss の静的検査テスト (AppId が旧と異なる・旧 AppId の定数が検出用だけに使われる・ガードパスが `windows_launcher.cs` とアプリ側定数と一致する・二重ガードの順序・アンインストールで DB・バックアップ・ログを削除しない) を追加する。Inno Setup 6.7.3 のコンパイルが成功すること (既存のコンパイル検査を新 iss に追随)。
- [ ] 実際のインストーラー・アンインストーラーでの競合拒否と旧版案内の挙動は ⑤ の Sandbox で確認する (ここでは自動検査まで)。

### PR ③ 自己利用ビルドモード

- [ ] `scripts/build_distribution.py` に `--personal-use` を追加する (3.3)。`build_type`・出力名・iss の `/D` 定義・開始画面・`AppVerName`・構成一覧・README の説明を更新する。排他指定・`pending` 中の `release` 拒否・旧成果物混入拒否・業務データ混入検査が自己利用版でも働くことをテストする。
- [ ] 成果物の許可リストに新アイコン・新 exe 名・ランチャーを反映し、旧名が残っていないことを検査する (旧名は旧版検出の定数に限る)。
- [ ] 実ビルド: `uv run --locked python scripts\build_distribution.py --personal-use` を新しい出力先で実行し、成功・SHA256・`build_type` を確認する。`--verification-only` も引き続き成功すること。

### PR ④ exe の自動検証の更新と PDF・Thunderbird の準備

- [ ] [verify_windows_exe.ps1](../../scripts/verify_windows_exe.ps1) を新 exe 名・新ガードで更新する。既存の検証 (起動・DB パス・二重起動・集計・シート出力・バックアップ・復元・タイムゾーン・日次 / 月次 PDF 診断) が新名称で成功することを確認する。
- [ ] Sandbox の手動手順用に、合成データ作成スクリプト ([create_manual_test_data.py](../../scripts/create_manual_test_data.py)・[create_work_log_photo_test_data.py](../../scripts/create_work_log_photo_test_data.py)) が Sandbox へ持ち込める形で使えるか確認し、必要なら Sandbox 向けの手順 (持ち込むファイル一覧・業務データを含めないこと) を整える。旧 v0.3.0 の検証用インストーラーは、該当コミットから `--verification-only` で再ビルドするか既存の出力を使う手順を README に書く (旧インストーラーは配布禁止の検証用であり、Sandbox 内にだけ置く)。
- [ ] PDF の診断 (`--diagnose-pdf`) の失敗詳細が、Sandbox で `console=False` の exe でも読み取れることを確認する。

### PR ⑤ Sandbox / VM の手動検証と記録

実データのない Windows 10 / 11 x64 の Sandbox または VM で行う。Thunderbird 以外は基本的にネットワークを無効にする (ビルド・取得を伴う項目だけ再接続し、結果と理由を記録する)。結果は環境・Windows 版・インストーラーの版と SHA256・確認日時・不具合とともに、本書の検証記録へ残す。

- [ ] 成果物の SHA256 を `Get-FileHash` で `SHA256SUMS.txt` と照合する。
- [ ] 新規インストール: ショートカットから起動し、ユーザー単位のインストール先・既定のデータルート・ガードの位置・アプリ選択画面の表示・タスクバー / ショートカットのアイコンを確認する。検針・業務日誌の両アプリを選べる。
- [ ] 旧版からの移行 (主検証): 旧 v0.3.0 検証用インストーラーを入れ、合成データを登録してバックアップを取る → 新インストーラーを実行し、旧版の検出・案内・旧アンインストールの誘導・完了確認を確認する。「いいえ」「旧アンインストール失敗」「旧版が実行中」では新規インストールが中止され、プロセスの強制終了がないこと。移行後、初回の検針選択で旧 DB が複写され、旧 DB・旧バックアップが変更されていないこと (ハッシュ)、担当者・集計・結果が引き継がれていることを確認する。
- [ ] 競合: 新アプリの起動中に同版インストーラー・アンインストーラーが拒否される。旧アプリの起動中に新インストーラーが拒否される。いずれもデータが保持される。
- [ ] 更新: 同版再インストール、異版更新 (版数を変えた別の隔離ソースコピーから作る。業務日誌 DB の移行を含む場合はそれも確認)。更新後のデータ保持。
- [ ] 業務日誌: 日誌の登録・写真・天気 (ネットワーク無効時の失敗の表示と手入力)・日次 HTML / PDF・月次 PDF・出力履歴が、依存 (Pango・MSYS2・フォント) を入れていない環境で動くこと。PDF の生成時間・ファイルサイズ・外部通信がないこと (ネットワーク無効での成功と、`--diagnose-pdf` の結果) を記録する (Q13 の技術面)。
- [ ] メール送付 (BM-Phase 8 の引継ぎ): インストール版 Thunderbird・既定プロファイル・架空アカウントで、レジストリ検出・プロファイル特定・ID の一致確認・添付・本文・未起動 / 起動中を確認する。インストール版 Thunderbird の版と `-compose` の挙動を記録する。ホストの実アカウント・実データは持ち込まない。
- [ ] バックアップ・復元: インストール後に 3 DB の一括バックアップを作成し復元して、保全 ZIP・別プロセスへの再起動・復元後のデータと保存先 (引継ぎ) を確認する。旧検針 DB (v6 以前) の単体復元も 1 件確認する。
- [ ] アンインストール: DB・バックアップ・ログ・`ui_settings.json` が残ることを確認する。再インストール後にデータが再利用される。
- [ ] 配布一式のサイズ (インストーラー・展開後) を記録する。
- [ ] 不具合があれば原因を修正する PR を挟み、該当項目を再確認する。全項目が成功するまで ⑥ に進まない。

### PR ⑥ 文書の統合・完了記録

- [ ] [要件定義](業務日誌アプリ要件定義.md) 3.1 (実行ファイル名・AppId のチェック)・8 章 (BM-Phase 7 の行と引継ぎ)・[業務日誌開発計画書](../work_log/業務日誌開発計画書.md) 7.1 (Q13: 技術面の確認結果と、正式決定の延期)・[README](../../README.md) (名称・インストール先・ガード・ビルド手順・自己利用版の位置付け・旧版からの移行・戻し方・実環境への導入手順・Sandbox の確認項目と結果) を更新する。検針 Phase 5 計画は凍結のまま変更せず、README に「配布の延期事項 (2.2)」を明記する。
- [ ] 延期事項 (2.2) を、本書の完了記録・README・要件定義 8 章に未完了として残す。「完了」と記録するのは自己利用版の Sandbox 検証までで、配布可能になったとは記録しない。
- [ ] 本書のチェック・検証記録を確認し、完了 (凍結) として `docs/building_manager/implemented/` へ `git mv` する。相対リンクを修正する。完了記録 PR の必須 CI と merge は PR 上で確認する。

## 5. テスト・検証

- [ ] Windows: `uv run ruff check`・`uv run ruff format --check`・`uv run pyright`・`uv run pytest --cov`。Ubuntu: 必須 CI (`QT_QPA_PLATFORM=offscreen`)。Windows ローカルでは offscreen を指定しない。
- [ ] `core/`・`db/` の行 coverage 90% 以上の維持 (本フェーズは主に配布資産・スクリプトのため、変更対象に対応する最小のテストを先に実行する)。必須チェック名 `test (windows-latest)`・`test (ubuntu-latest)` は変更しない。
- [ ] 配布の検査 ([test_distribution_build.py](../../tests/meter_reading_mini/test_distribution_build.py) 等): 旧名の残存なし (旧版検出定数を除く)・許可リスト・ビルドモード・`pending` の `release` 拒否・ガードパスの三者一致 (iss・ランチャー・アプリ)。
- [ ] 検証は一時保存先 (`BUILDING_MANAGER_MINI_DATA_DIR`) で行い、開発 PC の既定保存先・実データ・実 Thunderbird プロファイルを使わない。実インストールは Sandbox / VM だけで行う。
- [ ] 実行した検査と未実施・失敗理由を区別して記録する。延期事項を成功・完了と報告しない。

## 6. 完了条件

- 自己利用版インストーラーが新名称・新 AppId・新アイコンでビルドでき、Sandbox / VM で 4 章 PR ⑤ の全項目が成功している。
- 旧版が導入された環境から、旧版の検出・案内・アンインストールを経て移行でき、旧 DB・旧バックアップが変更されない。旧版との並存・二重起動・更新競合が拒否される。
- Windows / Ubuntu の必須 CI が成功し、正本・README・検証記録が更新され、本書が `implemented/` へ凍結移動されている。
- 延期事項 (2.2: ライセンス・第三者通知・対応ソースの監査、Release 自動化、Q13 の正式決定) が未完了として明記され、第三者への配布が行われていない。

## 7. リスクと留意点

- 旧アンインストールの失敗・キャンセル: 並存させない方針のため、新規インストールは中止となる。利用者が旧版を手動で削除して再実行できるよう、案内文に手順を含める。
- 旧ガードと新ガードの二重取得は順序を誤るとデッドロックする (3.2)。自動検査と Sandbox の両方で確認する。
- 自己利用版は監査未了のバイナリである。第三者へ渡さない・Release に添付しない・タグを切らないことを、ビルドの表示・README・完了記録に残す。
- 将来のシフト管理・定期作業記録アプリの統合時に、同じインストーラー・ガード・名称を再利用する。今回の名称は統合後の製品名 `building-manager-mini` と同じため、再度の切替は不要の想定である。
