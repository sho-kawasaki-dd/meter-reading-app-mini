# 建物管理 mini

施設内の検針業務と業務日誌を管理する、ローカル完結型の PySide6 デスクトップアプリです。
検針結果の入力・集計や業務日誌の作成・出力を PC で行い、検針現場では自己完結型の単一 HTML を Android の Chrome で開きます。
検針 HTML と結果は Quick Share 等で受け渡し、アプリ自身は外部通信や HTTP サーバーの起動を行いません。

備品在庫管理アプリ・業務日誌アプリとの将来統合を見据え、技術スタック・層構成・DB 接続規約・バックアップ基盤を共通化します。

## 開発状況と仕様の正本

現在はリポジトリ直下をプロジェクト基点として開発中です。
Phase 0 は完了しています。共通基盤・起動オーケストレーション (`app.py`)・品質ゲート設定・Windows / Ubuntu 用 CI workflow を整備し、GitHub の `main` 保護と必須チェックを設定しています。[本体 PR #1](https://github.com/sho-kawasaki-dd/meter-reading-app-mini/pull/1) で両 OS のチェック成功後に merge し、[失敗系検証 PR #2](https://github.com/sho-kawasaki-dd/meter-reading-app-mini/pull/2) で未成功チェックによる merge ブロックも確認済みです。
Phase 1 は完了しています。標準 sqlite3 Repository とコア業務ロジックを統合し、全品質ゲートが Windows / Ubuntu の必須 CI で成功しました。完了記録と作業計画書の凍結移動も済んでいます。
Phase 2 は 2026-10-28 に完了しました。単一 HTML 検針シート、スマホ入力・IndexedDB 自動保存・途中経過 JSON、MR1 / 結果 JSON の出力から Python パーサ・同期までを実装し、全体・`core/`・`db/` の coverage 90% 以上と Windows / Ubuntu の必須 CI 成功を確認しています。[完了記録](docs/meter_reading/implemented/フェーズ2_単一HTML検針シート・MR1結果パーサ計画.md) に詳細があります。Android 実機確認と PC 側の差分プレビュー・一括確定 UI は Phase 4 以降の対象であり、Phase 2 の完了には含めません。
Phase 3 は 2026-11-01 に完了しました。起動、メイン画面、マスタ管理、割当期間の計算条件訂正、設定、PC 直接入力・訂正、メーター交換・履歴訂正を利用できます。Windows での手動通し確認と両 OS の必須 CI 成功を確認し、完了記録 PR #29 を merge しました。[完了記録](docs/meter_reading/implemented/フェーズ3_メイン画面・マスタ・PC直接入力・交換UI計画.md) に詳細があります。
Phase 4 は 2026-11-04 に完了しました。実装・Windows ローカル品質ゲート・Android 実機確認を終え、PR #34・#35 で Windows / Ubuntu の必須 CI 成功後に完了記録を merge しています。moto g66j 5G (Android 16、Chrome 156.0.8078.79) で検針シートを確認し、Chrome 終了後・端末再起動後・HTML 移動後の入力復元と途中経過 JSON による回復を確認しました。MR1 / 結果 JSON の PC 取込と不正入力の拒否も確認済みです。詳細は[開発計画書](docs/meter_reading/ローカル検針管理アプリ開発計画書.md)と[Phase 4 完了記録](docs/meter_reading/implemented/フェーズ4_スマホ検針ダイアログ・差分プレビュー・一括確定計画.md)を参照してください。
Phase 5 は 2026-11-27 に一時クローズしました。これは正式完了ではなく、業務日誌・備品在庫管理アプリ等との統合を優先するための作業保留です。5a は集計機能を実装し自動テスト・自動操作確認を行いましたが、人手による通し確認が未実施です。5b はバックアップ・復元画面、候補検査、現行 DB の保全・置換と再起動を実装し、Python 実行と実 exe で自動検証しました。PR #38・#39 の Windows / Ubuntu 必須 CI は成功しています。5c は Windows x64 開発用 exe と検証用インストーラーのビルドを整備しましたが、対応ソース・通知の監査、Sandbox / VM でのインストール検証、Release は未完了です。未完了項目は [Phase 5 計画](docs/meter_reading/フェーズ5_集計・バックアップ・配布計画.md) に記録し、検証用成果物は引き続き配布禁止です。タグ付け・Release 作成・公開や Sandbox / VM 検証は実施していません。統合の要件・範囲は別途計画します。v0.1.1 改修の Windows / Ubuntu 必須 CI は PR #47 で成功しました。
BM-Phase 2 (共通設定 DB) は 2026-12-02 に完了しました。共通担当者・業務タイムゾーンへの移行、2 DB ZIP バックアップ／復元と中断復旧、旧 v1〜v6 検針 DB の照合復元を実装し、Windows / Ubuntu 必須 CI と Windows exe の人手による起動確認を完了しています。[完了記録](docs/building_manager/implemented/BM-Phase2_共通設定DB作業計画.md)を参照してください。業務日誌 DB を含む 3 DB 復元と BM-Phase 2 ZIP の互換性検証は BM-Phase 3 の対象です。
BM-Phase 3 (業務日誌基本) は 2026-12-03 に完了しました。クライアント・日誌・テンプレート・個別対応事項・写真・申し送り、アプリ切替、3 DB のバックアップ／復元と BM-Phase 2 ZIP との互換性を実装し、一時保存先での手動受入を確認しています。最新画面を含む Windows x64 exe の全自動検証と PR #96 の Windows / Ubuntu 必須 CI が成功しました。完了記録は[BM-Phase 3 作業計画](docs/building_manager/implemented/BM-Phase3_業務日誌基本作業計画.md)を参照してください。
BM-Phase 4 (検針データの取込) は 2026-12-07 に完了しました。取込・差分注記、系統 UUID のない既存検針 DB の保全付き修復とバックアップの系統確認付き復元を実装し、Windows exe の通し検証・手動受入と Windows / Ubuntu の必須 CI を確認しました。出力・メール送付は後続フェーズの対象です。仕様正本は[業務日誌開発計画書](docs/work_log/業務日誌開発計画書.md)、完了記録は[BM-Phase 4 作業計画](docs/building_manager/implemented/BM-Phase4_検針データ取込作業計画.md)を参照してください。
BM-Phase 5 (天気) は 2026-12-08 に完了しました。観測地点管理、気象庁からの取得・手入力・保存・差分注記、クライアント別の表示項目設定と、降水量合計・1 時間最大降水量・平均気温を実装しました。全体テスト・カバレッジゲート、Windows exe の一時保存先での既存 DB v4 → v5 移行・手動受入、Linux UI テスト・必須 CI の成功を確認しています。京都の見出し照合不具合も修正し、修正版 exe で 1 時間最大降水量の最新値 22.0 mm の表示を確認しました。修正前に登録した京都地点は修正版で再確認・保存してから天気を取得してください。完了記録は[BM-Phase 5 天気作業計画](docs/building_manager/implemented/BM-Phase5_天気作業計画.md)を参照してください。出力・出典表示・出力直前の再比較は BM-Phase 6 で扱います。
BM-Phase 6 (出力) は 2026-12-09 に完了しました。日次 HTML・PDF、月次 PDF、出力履歴、出力前再比較、提出対象写真と出典表示を実装し、Windows / Ubuntu の必須 CI と Windows exe の一時保存先での手動受入を確認しています。PDF は当面 WeasyPrint を暫定採用し、正式採用の決定、依存のない Windows Sandbox / VM での動作、ライセンス・対応ソースの最終確認は BM-Phase 7 に引き継ぎます。Q13 は未決のままです。[完了記録](docs/building_manager/implemented/BM-Phase6_出力作業計画.md)を参照してください。
BM-Phase 8 (メール送付) は実装・自動検証済みですが、自己利用版では無効です (送付・履歴・設定の入口は表示されず、Thunderbird 連携も行いません)。有効化・Sandbox 手動検証・インストール版 Thunderbird での確認は BM-Phase 7 の完了後に行います。別プロファイル起動中の動作の実機確認も未了です。実データで使用しないでください。業務日誌 DB は v9 に移行し、旧版へのダウングレードには対応しません。[作業計画](docs/building_manager/BM-Phase8_メール送付作業計画.md)を参照してください。
SH-Phase 1 (シフト管理の骨格・マスタ) は 2026-12-12 に完了しました。開発実行 (`uv run python -m building_manager_mini`) のアプリ選択画面に「シフト管理」が表示されます。仕様は[シフト管理アプリ要件定義](docs/shift/シフト管理アプリ要件定義.md)、検証結果は[完了記録](docs/shift/implemented/SH-Phase1_アプリ骨格・マスタ作業計画.md)を参照してください。
SH-Phase 2 (対象月・希望入力・手作成・制約評価器) は 2026-12-14 に完了しました。[完了記録](docs/shift/implemented/SH-Phase2_対象月・希望・手作成・制約評価器作業計画.md)を参照してください。SH-Phase 3 (CP-SAT によるシフト自動生成・進捗と中断・固定セルを残した再生成・生成履歴・ソルバー設定) は 2026-12-14 に完了しました。Windows / Ubuntu の必須 CI が成功し、人手受け入れ項目も確認済みです。[完了記録](docs/shift/implemented/SH-Phase3_CP-SAT自動生成作業計画.md)を参照してください。
SH-Phase 4 は 2026-12-15 に完了しました。確定・版管理・変更履歴、CSV / xlsx / PDF 出力を実装し、一時保存先での通し受入、Excel 365 での数式無効化確認、ローカル品質ゲートと Windows / Ubuntu の必須 CI を確認しています。[完了記録](docs/shift/implemented/SH-Phase4_確定・版数・変更履歴・出力作業計画.md)を参照してください。
SH-Phase 5 (日報連携) は 2026-12-16 に完了しました。確定シフトの公開読取 API、クライアント別設定、日誌への自動・手動取込、日別内容ハッシュによる差分確認、日次 HTML・PDF と月次 PDF の出力前再比較を実装しました。業務日誌 DB は v9 で、4 DB のバックアップ・復元にシフト写しと確認記録を含みます。一時保存先で手動受入し、4 DB 復元後の差分注記と、Windows 実ビルドでのシフト連携なし起動・PDF 出力を確認しました。[完了記録](docs/shift/implemented/SH-Phase5_日報連携作業計画.md)を参照してください。
SH-Phase 6 の文書・検証記録は 2026-12-23 に整理しました。0.5.0 の検証用・自己利用版にはシフト管理・CP-SAT・出力機能が同梱され、Windows / ネットワーク無効 Sandbox で複数の業務フローを確認していますが、全検証項目が完了したわけではありません。依存の法的監査・対応ソースの最終照合・OR-Tools 再現ビルドの byte-for-byte 一致・必須 GitHub CI は未完了です。すべての監査状態は `pending` で、通常 `release` ビルドは禁止、0.5.0 のタグ・Release は作成していません。検証用・自己利用版を第三者へ譲渡しないでください。[完了記録](docs/shift/implemented/SH-Phase6_配布作業計画.md)と[要件定義](docs/shift/シフト管理アプリ要件定義.md)を参照してください。

現在の統合アプリ版数は **v0.5.0** で、検針 DB スキーマは v9 です。PC のマスタ画面「検針順路」で場所・場所ごとのカテゴリ・カテゴリ内の測定定義の順を設定でき、新しく出力するスマホ検針シートに反映します。設定を変更した後はアプリでシートを再出力してください。以前に出力したシートと途中入力の順序は変わらず、結果の取込は引き続きできます。v0.5.0 は検証用・自己利用版であり、通常配布・タグ・Release は未実施です。
日次の測定定義を主定義として、日次 1 回・週次・月次・隔月の測定定義を連動させられます。入力は主定義側で 1 回行い、結果を同一トランザクションで連動定義へ書き写します。PC 直接入力・スマホ取込・連動定義の履歴表示に対応し、連動定義ごとの倍率と前回値で使用量を計算します。連動設定前に出力したシートからの取込も主定義の入力として扱います。連動シートの Android 実機確認も完了しています。仕様・実装記録は[測定定義の検針連動計画](docs/meter_reading/implemented/測定定義の検針連動計画.md)を参照してください。

- 並び順未設定時は、場所名 (同名なら場所 ID)、カテゴリ (`electricity` → `gas` → `water` → `boiler` → `others`)、測定定義名 (同名なら定義 ID) の順です。従来のシートに比べて、`boiler` と `others` の混在、同じ場所 ID の場所名不一致、同名定義の順序が変わる場合があります。基本多言語面外の文字を含む名前では Python とブラウザーの文字列比較差により順序が異なる場合もあります。
- 旧単体 DB・バックアップ (スキーマ v1〜v6) は初回移行・旧単体復元で v9 まで移行し、共通 ZIP に含まれる v7・v8 の検針 DB も復元時に v9 へ移行します。連動履歴・書き写し元を含むデータも、検針 DB と共通 DB を組み合わせた業務整合性検査の対象です。v9 の DB・バックアップを旧版アプリで開く・復元するダウングレードには対応しません。
- 読値のみを記録する数値型の測定定義 (`raw_only` / `decimal_string`) では、PC 直接入力・訂正、スマホ検針、交換時の旧最終・新初期読値に負数を使えます。差分方式 (`delta`) の読値には負数を使えません。どちらの方式でも `-0` や `-0.00` はエラーです。ゼロは `0` と入力してください。
- **スマホで負数を入力するには、v0.2.3 以降で検針シートを再出力してください。** それ以前のシートには「±」ボタンがなく、負数を入力できません。旧シートで出力した非負の結果は引き続き取り込めます。
- 警告閾値・読値初期値には新たに負のゼロを登録できません。旧 DB・バックアップに保存済みのこの 2 項目に限り、読み出し・復元時に `-0.00` を `0.00` として扱い、保存文字列は変更しません。負の読値を保存した DB・バックアップを旧版で開く・復元するダウングレードには対応しません。
- 前版 v0.2.3 の検証用インストーラーの検証記録は [v0.2.3 の計画書](docs/meter_reading/implemented/v0.2.3_raw_only読値の負数許容計画.md#7-検証記録)を参照してください。v0.3.0 は検針シートへの順路反映・MR1 取込・v5 DB の移行を確認済みです。Android 実機 (F-52E、Android 16、Chrome 158.0.81 27.44) では検針シートでの入力と端末再起動後の入力復元を確認しました。検証用インストーラー自体は実行しておらず、Sandbox / VM でのインストール・更新・アンインストール、正式配布・Release は未実施です。詳細と成果物の SHA256 は [v0.3.0 の計画書](docs/meter_reading/implemented/v0.3.0_検針順路並び順設定計画.md#7-検証記録)を参照してください。
- 以前の機能の検証記録: [使用量集計 JSON](docs/meter_reading/implemented/v0.2.2_使用量集計JSON一括出力計画.md)、[検針シートの予定日表示](docs/meter_reading/implemented/検針シート予定日表示・日付時刻分類計画.md)、[履歴・CSV 出力](docs/meter_reading/implemented/検針履歴閲覧・CSV出力計画.md)。

- **仕様の正本**: [ローカル検針管理アプリ開発計画書](docs/meter_reading/ローカル検針管理アプリ開発計画書.md)
- **開発規約**: [Copilot 開発ガイドライン](.github/copilot-instructions.md)
- **旧構成の参考記録**: [旧企画書](docs/meter_reading/archive/オフライン対応・Wi-Fi同期型_検針システム企画書_v4.md)

旧企画書は変更せず、仕様が異なる場合は開発計画書を正とします。旧企画書は旧サーバー・Android 構成の参考記録であり、その構成を現行アプリへ持ち込みません。

## 対象環境

- PC: Windows 10 以上、Linux (Python 環境を用意して実行)
- スマートフォン: Android / Chrome
- Python 3.13 以上 (`requires-python = ">=3.13"`)
- パッケージ管理: uv、ビルドバックエンド: hatchling
- 主要依存: PySide6、platformdirs、pydantic、tzdata
- DB: SQLite (`sqlite3` 標準モジュール)
- PC 画面: 1366×768 以上、文字サイズ 150% でも操作可能な設計

運用は単一 PC・単一プロセスを前提とします。複数 PC からの同時 DB 編集、FastAPI / uvicorn、
mDNS 探索、ネイティブ Android アプリ、コードペアリング、端末ロックは対象外です。
実行時は完全オフラインで動作させますが、開発用依存や Chromium の初回取得にはネットワークが必要です。

## 主な機能 (実装予定を含む)

- 物理メーター・測定定義・スケジュール・担当者の管理
- 日次・週次・月次・隔月の予定枠生成、未生成分の補完 (backfill)、締め時刻による自動クローズ
- 月次・隔月の測定定義ごとの月別検針日登録・変更・取消 (複数定義への一括指定を含む)
- 予定日・検針時間別に分類した単一 HTML 検針シートの出力、結果テキスト / JSON の取込、予定日時・前回実測日時を含む差分プレビューと一括確定
- PC 直接入力・訂正
- ロールオーバー補正、交換時刻以降に期間が重なる既存割当との周期競合を避けたメーター交換、交換境界の計算、過去の訂正に伴う後続実測値の連鎖再計算
- 使用量集計、QtCharts によるグラフ、CSV / PNG と全対象の JSON 出力
- 測定定義ごとの検針履歴、交換境界・監査情報の閲覧と CSV 出力
- マスタ画面で設定する検針順路 (場所 → 場所内カテゴリ → カテゴリ内測定定義) と、スマホ検針シートの順路表示・同一場所内の「次へ」導線
- 手動バックアップ・検査付き復元、多重起動防止、フォント・文字サイズ設定
- Windows インストーラーによる配布

### 業務日誌の基本操作

起動時のアプリ選択画面で「業務日誌」を選ぶと、検針管理と同じウィンドウで利用できます。画面最上部で操作・保存担当者を選び、共通設定画面でクライアントを登録した後、クライアント別テンプレート、業務日ごとの日誌と版数、日付をまたぐ個別対応事項・写真を管理できます。社内申し送りは上部の注記で未完了・期限切れ・未読の件数を確認し、「申し送りを開く」から閲覧・登録・既読・完了等を行います。天気は天気概況 (昼・夜)、降水量合計・1 時間最大、最高・平均・最低気温、平均・最低湿度を気象庁から取得・差分確認でき、手入力もできます。

作成済みの日誌は、一覧で対象業務日を選んで「表示・作成」を押すか、一覧行をダブルクリックまたは Enter で開くと、モーダルの編集ダイアログで編集できます。未作成の日誌は「表示・作成」で作成してから開きます。ダイアログには「記入欄」「個別対応事項」「検針データ」「天気」のタブがあり、天気は取得・手入力できます。天気タブに表示する項目は、クライアントの「観測地点の設定」の「日誌に表示する天気の項目」で選びます。表示しない項目は日誌の画面・出力に表示せず、取得・入力・検索の対象からも外します。設定の変更は今後作成する日誌に適用され、作成済みの日誌の表示は変わりません。個別対応事項の一覧行はダブルクリックでも編集できます。保存・閉じる操作は常時表示されます。未保存の編集がある状態で閉じる場合は、保存・破棄・取消を選びます。無効化済みクライアントの日誌は閲覧専用です。

保存済みの日誌は編集画面の「HTML 出力」「PDF 出力」で、月次 PDF は一覧の対象月を選んで出力します。出力担当者を選択し、未保存の変更は先に保存してください。出力前に検針・天気の警告、月次の未作成日、予想サイズを確認します。提出許可が取り消された検針項目がある場合は日誌から外すまで出力できません。保存先は毎回選択し、出力後にサイズと保存先を表示します。申し送りと提出対象外の写真は出力しません。PDF の出力履歴は日誌一覧と編集画面で確認でき、HTML のみの出力は PDF 出力済みとして数えません。

メール送付は自己利用版では無効で、送付・履歴・設定の画面入口はありません。BM-Phase 8 で有効化・検証する際は、一時保存先と架空の担当者・宛先を使用します。共通設定で担当者の差出人アドレスを登録し、業務日誌設定の「メール送付の設定」でクライアント別の宛先・テンプレートを設定します。「Thunderbird の設定」で実行ファイル・プロファイルを確認または指定し、担当者の差出人と一致する ID があることを確認します。Windows の Thunderbird デスクトップ版を対象とし、別プロファイル起動中のインストール版などの手動検証は未完了です。

BM-Phase 8 で機能を有効化した後は、保存済みの日誌の「メール送付」から出力前確認・PDF 生成・宛先と本文の確認を行い、Thunderbird の作成画面の起動を要求します。起動要求は送信成功を意味しません。利用者が Thunderbird で内容を確認して送信し、業務日誌の「メール送付履歴」で担当者を選んで結果を記録します。本文を自動で渡せない場合は表示された本文を手動でコピーします。未確認の記録は送信済みフォルダーを確認し、結果を記録してください。送付一時ファイルはバックアップに含まれず、履歴画面で削除の再試行と残存ファイルの照合ができます。

業務日誌の設定でクライアントごとに提出を許可する測定定義と記載項目を設定し、作成済みの日誌の編集ダイアログから「検針データを取込」でプレビューできます。選択した項目は日誌の保存で写しとして確定し、検針の値を自動では上書きしません。ダイアログを開いたとき・「再確認」で差分を確認し、要確認の項目は警告バッジで示します。許可された項目は「最新値に更新」または「現状維持 (確認済み)」を選べます。検針アプリ側の値を変更した後は、ダイアログを閉じて再度開いてください。未検針・欠測は 0 と区別し、検針日以外の項目は通常表示から省きます。設定・取込・差分の詳細は[業務日誌開発計画書](docs/work_log/業務日誌開発計画書.md#5-取得元データの取込と差分注記)を参照してください。

日誌一覧では、業務日の期間または「全期間」を選び、記載事項の語句を入力して「検索」または Enter で検索できます。テンプレート欄の値・備考、個別対応事項の内容、写真の説明、検針の写し (検針日以外を除く)、値のある天気概況 (昼・夜、日誌で表示しない項目を除く) が対象です。全角・半角、英字の大文字・小文字、ひらがな・カタカナを区別せず、空白区切りの語句をすべて含む日誌を表示します。結果には該当箇所の抜粋が表示され、選択して日誌を開けます。保存済みの内容だけが対象で、未保存の変更は反映されません。検索語は正規化前 500 文字以内、正規化後 100 文字以内、5 語以内です。

データルートは他のアプリと共通で、業務日誌 DB は `work_log\work_log.db` に保存されます。業務日誌 DB を含む ZIP バックアップは共通設定 DB・検針 DB と同じ組として作成・復元されます。作成済み DB のみを収録し、表示設定とログは含みません。BM-Phase 2 形式の ZIP も復元できますが、残置する業務日誌 DB と担当者参照・業務タイムゾーンが整合しない場合は置換前に拒否します。保存先と復元手順は[データ保存先とバックアップ・復元](#データ保存先)を参照してください。

## 開発環境の準備

プロジェクト定義はリポジトリ直下の [pyproject.toml](pyproject.toml) にあります。
Python 3.13 と uv を用意し、リポジトリのルートから PowerShell で実行します。

```powershell
uv sync --locked
```

依存関係を追加・変更するときは `uv lock` で `uv.lock` を更新し、差分を確認してから
`uv sync --locked` でロックファイルどおりに同期します。通常の環境構築・CI では `uv sync --locked` を使用します。

### Windows で PDF 出力を実行する場合

WeasyPrint の実行には Pango が必要です。MSYS2 をインストールし、UCRT64 ターミナルで次を実行します。

```sh
pacman -S --needed mingw-w64-ucrt-x86_64-pango
```

その後、アプリやテストを起動する PowerShell で DLL の場所を設定します (既定の MSYS2 インストール先の場合)。

```powershell
$env:WEASYPRINT_DLL_DIRECTORIES = 'C:\msys64\ucrt64\bin'
```

この設定をした同じ PowerShell から `uv run ...` を実行してください。MSYS2 の場所を変更した場合は、UCRT64 の `bin` ディレクトリに合わせて値を変更します。

## 検査・テスト

以下はリポジトリのルートで実行する共通の品質ゲートです。
検査対象は `pyproject.toml` に定義しています。Ruff・Pyright・pytest に対象外設定はありません。
coverage は `core/mobile_reading.py` を含むパッケージ全体を対象とし、全体・各アプリの `core/`・`db/`・業務日誌の `weather_fetch/`・共通基盤の `pdf_render/` の行 coverage それぞれ 90% 以上を必須にします。GitHub Actions では Windows / Ubuntu の両ジョブで各閾値を個別に検査します。

```powershell
uv run playwright install chromium
uv run ruff check
uv run ruff format --check
uv run pyright
uv run pytest --cov
uv run coverage report --fail-under=90
uv run coverage report --include="*/meter_reading_mini/core/*" --fail-under=90
uv run coverage report --include="*/meter_reading_mini/db/*" --fail-under=90
```

- 型検査は `core/`・`db/` を strict、`ui/` を standard とします。
- Phase 0 で設定した coverage 対象の行カバレッジ目標は 90% 以上です。
- ブラウザテストは生成 HTML を `file:` URL で開き、HTTP サーバーを起動せず実施します。
- Playwright / Chromium 未準備を理由にブラウザテストをスキップしません。
- Ubuntu CI では `uv run playwright install --with-deps chromium` でシステム依存も準備します。

### Linux のヘッドレステスト

```sh
QT_QPA_PLATFORM=offscreen uv run pytest --cov
uv run coverage report --fail-under=90
uv run coverage report --include="*/meter_reading_mini/core/*" --fail-under=90
uv run coverage report --include="*/meter_reading_mini/db/*" --fail-under=90
```

通常の GUI 起動では `QT_QPA_PLATFORM=offscreen` を設定しません。
テスト DB は `:memory:` または `tmp_path` を使い、実データの保存先は使用しません。

## アプリの起動

リポジトリのルートで実行します。共通のアプリ選択画面が起動し、「検針管理」を選ぶと検針アプリが開きます。現在利用できる機能は上記の開発状況を確認してください。

```powershell
uv sync --locked
uv run python -m building_manager_mini
```

実データと分離して動作を確認するときは、一時フォルダを指定して起動します。

```powershell
$env:BUILDING_MANAGER_MINI_DATA_DIR = "<一時フォルダ>"
uv run python -m building_manager_mini
```

### 共通基盤の旧起動入口・初回移行

現在の起動入口は `uv run python -m building_manager_mini` です。旧コマンド
`uv run python -m meter_reading_mini` は新コマンドを案内して終了し、アプリや DB を開きません。

保存先の環境変数は次の組合せで扱います。

| `BUILDING_MANAGER_MINI_DATA_DIR` | `METER_READING_MINI_DATA_DIR` | 動作 |
| --- | --- | --- |
| 未指定 | 未指定 | 新ルート `%APPDATA%\building-manager-mini` を使い、旧既定ルート `%APPDATA%\meter-reading-mini` の検針 DB を移行元として探します |
| 指定 | 未指定 | 指定先を新ルートに使い、旧既定ルートは探しません |
| 指定 | 指定 | 新変数の指定先を新ルート、旧変数の指定先を移行元として使います |
| 未指定 | 指定 | 実データを誤用しないよう、ロック・DB・ログを作成せず起動を中止します |

新ルートと旧保存領域・旧ログ領域が同一または親子になる指定も拒否します。旧変数を指定するときは、新変数にも旧領域と重ならない新しい保存先を指定してください。

アプリ選択画面で「検針」または「共通設定」を開くと DB の状態を確認します。新規環境で共通設定を先に開いた場合は共通設定 DB (v1) だけを作成し、検針を開くと検針 DB (v7) も作成します。既存の共通 DB に検針の移行記録がなく、新旧どちらにも検針 DB がなければ、検針 DB だけを作成します。

共通 DB がまだない場合、旧 v1〜v6 検針 DB は初めて DB を準備するときに移行します。旧保存先から移行する場合は確認後に複製し、原本は変更しません。新ルートにある旧 DB を移行する場合は移行前の DB を単体ファイルに保全します。共通 DB と検針 DB の片側欠損や移行状態の不整合は自動修復しません。既存の DB やバックアップを削除せず、表示された案内と[バックアップ・復元](#バックアップ復元)の手順を確認してください。

手動確認用のサンプルデータを作る場合は、リポジトリルートで次を実行します。
既定では OS の一時フォルダーに新しい DB を作り、既存 DB がある保存先への上書きは拒否します。

```powershell
uv run python scripts/create_manual_test_data.py
```

作成先はコマンド出力に表示されます。表示された環境変数の設定と起動コマンドを使ってください。
担当者・複数場所のメーター・日次/週次の測定定義・直近の予定枠を作り、過去枠の既定 50% に PC 入力の実測値を登録します。残りは自動クローズ状態で残します。
実測の割合は `--measured-percent 80` のように 0〜100% で変更でき、予定枠の過去日数は `--days-back 30`、作成先は `--data-dir <フォルダー>` で指定できます。

### 手動確認用データの作成・削除 (PowerShell)

リポジトリルートで次を実行すると、毎回新しい一時フォルダーに確認用 DB を作成し、
その DB を使ってアプリを起動します。アプリ終了後は保存先の環境変数を元に戻します。

```powershell
$dataDir = Join-Path ([System.IO.Path]::GetTempPath()) ("meter-reading-phase4-" + [guid]::NewGuid().ToString('N'))

uv run python .\scripts\create_manual_test_data.py `
    --data-dir "$dataDir" `
    --days-back 14 `
    --measured-percent 50

if ($LASTEXITCODE -ne 0) {
    throw '手動確認用データの生成に失敗しました。'
}

$previousDataDir = $env:BUILDING_MANAGER_MINI_DATA_DIR
try {
    $env:BUILDING_MANAGER_MINI_DATA_DIR = $dataDir
    Write-Host "確認用データの保存先: $dataDir"
    uv run python -X faulthandler -m building_manager_mini
    $exitCode = $LASTEXITCODE
    Write-Host "アプリ終了コード: $exitCode"
    if ($exitCode -ne 0) {
        throw "アプリが異常終了しました。終了コード: $exitCode"
    }
}
finally {
    $env:BUILDING_MANAGER_MINI_DATA_DIR = $previousDataDir
}
```

終了時の調査用に `faulthandler` を有効にし、正常終了時も含めて終了コードを表示します。
異常終了した場合は、終了コードと端末に出力された診断情報、および保存先の `logs/app.log` を確認してください。
ネイティブクラッシュの診断情報は端末に出力され、`logs/app.log` に残らない場合があります。

「スマホ検針」から HTML を同じ一時フォルダーへ出力し、確定担当者には「確認担当」を選びます。
MR1・結果 JSON・途中経過 JSON は画面操作で作成します。

確認後はアプリを終了し、必要な記録を退避してから、同じ PowerShell で次を実行します。
別の PowerShell を使う場合は、先に `$dataDir` へ上記で表示された保存先を設定してください。
削除対象は OS の一時フォルダー直下にある、この手順の命名規則に一致するフォルダーだけに制限します。
DB・ログ・出力した HTML / JSON など、対象フォルダー内の全ファイルを削除します。
スマホや別の場所へコピーしたファイルは削除されません。

```powershell
if ([string]::IsNullOrWhiteSpace($dataDir)) {
    throw '削除対象の $dataDir を設定してください。'
}

$target = Get-Item -LiteralPath $dataDir -Force -ErrorAction Stop
$pathSeparators = [char[]]@(
    [System.IO.Path]::DirectorySeparatorChar,
    [System.IO.Path]::AltDirectorySeparatorChar
)
$tempRoot = (Get-Item -LiteralPath ([System.IO.Path]::GetTempPath()) -Force -ErrorAction Stop).FullName.TrimEnd($pathSeparators)
$targetParent = $target.Parent
if (
    -not $target.PSIsContainer -or
    ($target.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -or
    $null -eq $targetParent -or
    $targetParent.FullName.TrimEnd($pathSeparators) -ne $tempRoot -or
    $target.Name -cnotmatch '^meter-reading-phase4-[0-9a-f]{32}$'
) {
    throw '安全のため削除を中止しました。作成時の一時フォルダーを指定してください。'
}

Write-Host "削除対象: $($target.FullName)"
Remove-Item -LiteralPath $target.FullName -Recurse -Force -Confirm -ErrorAction Stop
```

### Linux での起動

Linux では Qt の OS 依存も必要です。Ubuntu 系の準備例:

```sh
sudo apt-get update
sudo apt-get install --yes \
  libegl1 libgl1 libxkbcommon0 libdbus-1-3 libfontconfig1 libxcb-cursor0 \
  libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0
uv sync --locked
uv run python -m building_manager_mini
```

## 基本操作

### マスタと設定

1. アプリ選択画面の「共通設定」で担当者を登録します。検針画面の「マスタ管理」→「担当者」からも同じ共通設定を開けます。共通設定では追加・改名・有効／無効の切替、任意の差出人メールアドレスの登録・変更・解除ができ、UUID は選択してコピーできます。氏名の重複は登録できません。保存すると検針の担当者選択欄へ即時反映されますが、過去記録の担当者名は変わりません。
   メイン画面の「マスタ管理」で物理メーターを登録し、同じ場所の有効なメーターを初期割当として測定定義を登録します。場所名はメーターごとではなく場所単位で一括変更します。
   作成時に周期別既定または定義別スケジュールを選べます。数値・差分計算の定義では初期割当の読値初期値も指定でき、初回使用量の基準に使います。既存定義は初回実測・交換前などの条件を満たす場合に限り、属性とは別に初期値を保存・訂正・解除できます。
2. 測定定義別のスケジュールを編集するか、「周期既定に戻す」を選択します。適用開始日と履歴を確認できます。
   月ごとの日程が決まっている場合は「マスタ管理」→「月別検針日」で対象月を選び、月次・隔月の測定定義を選択して日付・担当者・任意の理由を入力します。複数定義への一括指定・取消ができ、プレビューで変更内容を確認してから確定します。指定日は対象月内に限られ、取消後や未登録月は通常のスケジュールに戻ります。処理済みの月・過去月は変更できません。
3. 「設定」で締め時刻、周期別スケジュール、検針時間ごとの配信オフセット、フォント・文字サイズを変更できます。業務タイムゾーン欄のボタンから共通設定を開けます。タイムゾーンの変更は、予定枠・測定定義・割当・結果・交換・集計式版・初期既定以外のスケジュール／オフセット履歴がない場合だけ可能です。各項目を個別に保存すると、表示設定は即時反映され、業務設定は予定枠の更新に連携します。
4. 計算条件を訂正する場合は「マスタ管理」の「計算条件の訂正」で対象の割当期間・担当者・訂正理由を指定し、影響を確認してから確定します。入力や対象が変わった場合は再プレビューが必要です。

### 初期設定と PC 直接入力

1. 担当者、物理メーター、測定定義、周期別スケジュールを登録します。
2. 起動時・シート出力時に未生成の予定枠を補完します。締め時刻 (初期値 `07:00`) を過ぎると、
   前日以前の未消化枠が `auto_closed` になります。
3. 対象業務日・周期・状態・場所等で予定枠を選び、「PC 直接入力・訂正」で結果状態、測定値または力率、記録日時、担当者、備考を入力します。力率が 100% のとき、位相は力率1に固定されます。
4. 入力に応じて表示される前回値・使用量・警告・検証結果を確認して保存します。プレビューは DB を変更せず、確定時にも入力と DB の状態を再検証します。記録日時は業務タイムゾーンで入力し、未来日時や夏時間の存在しない・重複する日時は指定できません。
5. 過去枠への追加入力・訂正では後続の前回値・使用量と交換境界も再計算します。
   `auto_closed` への後日入力も受け付け、確定後は `completed` に更新します。

設置場所 (`location_id`)、物理計器 (`meter_id`)、論理的な測定対象 (`measurement_definition_id`) は
分離して管理します。メーター交換後も場所を不変の集計キーとして履歴を継続します。
使用中マスタは論理削除で保護します。

### スマホ検針

1. PC のメイン画面で「スマホ検針」を開き、「シート出力」で対象業務日の HTML を保存します。既定は 1 日分の全枠で、検針時間・周期を複数選んで絞れます。出力時の担当者選択は不要です。
2. HTML を Quick Share 等で Android へ渡し、Files から Chrome で開きます。
   CSS・JavaScript・対象データは HTML 内に含め、外部通信は行いません。
3. 予定日・検針時間ごとのタブ、場所別表示、未入力フィルタを使い、実測・見送り・検針不能・計器不良を入力して確認します。
   場所とカードは「検針順路」の設定順に表示し、「次へ」は同じ場所の表示中の未確認枠へ進みます。カードに予定日時・周期を表示し、前回実測値には参照元の予定日時を示します。同一シートの先行枠の実測値は、後続枠の表示上の前回値・参考使用量に引き継ぎます。
4. **確認済みの正常な枠が 1 件以上あれば、未確認枠が残っていても結果を出力できます。**
   未確認枠は結果に含めません。全件確認が必要な在庫アプリの棚卸とは異なります。
5. `MR1:<Base64>.<CRC32>:END` 形式の結果テキスト、または結果 JSON を PC へ戻します。
   コピー・保存に失敗した場合は、結果テキスト表示から手動コピーします。
6. PC の「結果取込・確定」で結果テキストを貼り付けるか、結果 JSON を読み込みます。貼付・ファイル読込後は自動でプレビューし、テキストを手編集した場合は「プレビュー」を押します。
7. 予定日時・前回実測の参照元日時・前回値・今回値・使用量・警告・採否区分を確認し、有効な確定担当者を選んで一括確定します。重複・古い入力・拒否された行がある場合は、除外理由を確認して採用可能な行だけを確定できます。

入力の変更・再読込開始・解析 / プレビュー / 確定の失敗時は旧プレビューを破棄し、再プレビューまで確定できません。スマホの参考計算だけを信用せず、確定時に PC 側で入力と DB の状態を再検証・再計算します。
出力済みシートには後から設定・変更した読値初期値は反映されません。スマホの前回値・参考使用量が古い場合も、PC 取込時には最新の DB に基づいて再計算します。
シート生成処理後は保存失敗・キャンセル時も含めて一覧を再読込し、確定後も結果を反映します。再読込に失敗した場合はエラーを通知し、古い一覧を消去します。

#### シート対象・再検針と PC 入力との競合

シートは指定した業務日 1 日分です。現在業務日以前を指定できますが、過去の未完了枠をまとめて収録する方式ではありません。未来日は指定できません。

| 予定枠の状態 | 新しく出力するシートへの収録 |
| --- | --- |
| `open` (未消化) | 対象 |
| `auto_closed` (自動クローズ) | 対象。後日入力を確定すると `completed` になり、必要な後続使用量も再計算 |
| `completed` (完了) | 対象外 |
| `superseded` (差し替え済み) | 対象外。旧枠への取込も拒否 |

**予定枠の完了と、実測できたかどうかは別管理です。** 実測だけでなく、見送り・検針不能 (到達不能)・計器不良 (計器故障) の結果を保存した場合も、予定枠は `completed` になります。これらの枠は新規シートには再掲載されません。再検針して実測値が得られた場合は、PC 直接入力・訂正で更新できます。

一方、完了前に出力した HTML からその枠が自動で消えることはなく、PC の変更もスマホへ自動反映されません。そのシートから結果が戻った場合は、完了済みという理由だけでは拒否せず、同じ予定枠の保存済み結果と入力更新時刻 (`client_updated_at`) を比較します。

| スマホ結果の入力更新時刻と PC の保存済み結果との比較 | 取込時の扱い |
| --- | --- |
| 古い | 「古い入力」として除外し、保存済みの値・状態を維持 |
| 新しい | 業務検証を通れば「採用: 上書き」。確定時にスマホの値・状態へ置換 |
| 同時刻 (UTC 秒単位に正規化後) | 内容が異なれば後着のスマホ結果を採用 |
| 更新時刻・記録日時・結果状態・測定値・構造化入力・備考がすべて一致 | 重複として扱い、更新しない |

- この判定は、PC で実測値を登録した場合も、検針不能・計器不良を登録した場合も同じです。PC の結果を永久に優先するロックではありません。
- 例: PC で 10:00 に検針不能を保存した後、スマホの最終更新が 9:50 なら除外します。10:10 に実測値を入力・確認した結果なら、業務検証後に上書きできます (端末の時計が正しい場合)。
- 比較するのは取込時刻・HTML 出力時刻・記録日時ではなく、入力更新時刻です。スマホでは入力編集や確認操作でも更新されるため、端末の時計ずれに注意してください。
- PC 直接入力・訂正は業務検証を通れば常に採用し、更新時刻には「PC の現在時刻」と「保存済み更新時刻 + 1 秒」の遅い方を設定します。
- 取込時の使用量は PC の最新 DB を基に再計算します。プレビュー後に関連 DB 状態が変わった場合は確定を中止し、再プレビューを求めます。古い入力・重複・拒否が混在しても、採用行が 1 件以上あれば採用行のみ確定できます。

仕様の詳細は、[開発計画書](docs/meter_reading/ローカル検針管理アプリ開発計画書.md)の 5.1「コア計算・データ整合性ルール」と 5.2.1「検針シート HTML の出力」を参照してください。

#### 途中保存と回復

- IndexedDB に `sheet_id` ごとの途中状態を自動保存します。`localStorage` は使用しません。
- 「保存済み」は最新変更の保存トランザクション完了を示し、電源断後まで保証する表示ではありません。
- 空欄・入力エラーを含む途中状態も保持しますが、不正な枠は確認済みになりません。
- 保存失敗・既存データの読込失敗・別タブとの競合は警告し、自動上書き・自動マージしません。
- 途中経過 JSON を手動保存・読込できるようにします。同一シートであることを検証し、
  承認後に現在の入力全体を置き換えます。途中経過 JSON は PC 側の結果取込には使用できません。
- HTML・結果・途中経過 JSON は業務情報を含むため安全に保管し、不要になったら手動で削除します。
  結果出力・確定後も自動削除しません。

検針アプリ自身の実機確認では、2026-11-04 に moto g66j 5G (Android 16、Chrome 156.0.8078.79) で、
Quick Share → Files → Chrome の経路を使い、Chrome 終了後・端末再起動後・端末内で HTML を別フォルダーへ移動した後の自動復元と、
途中経過 JSON による退避・回復を確認しました。この条件以外の端末・ブラウザ・プライベートモードや、
ブラウザデータ消去後の回復は保証しません。
アプリ更新によって配布済み HTML やその途中データが自動更新されることもありません。
検針順路の設定はシート出力時に埋め込まれるため、設定後に作成済みシートの表示順は変わりません。

v0.2.1 の日付オフセットを含むシートの Android 実機確認は未実施です。
合成データで出力したシートを Chrome で開き、タブの時系列・カードの日付・前回値の日時、
入力・自動保存・再開・結果出力を確認してください。端末・Android / Chrome の版、
受渡し・起動経路、HTML 移動後の復元可否と結果を、業務情報を含めずに記録してください。

#### v0.2.3 の Android 実機確認手順 (未実施)

1. v0.2.3 で「読値のみ」と「差分方式」の合成データを含む検針シートを新たに出力し、Quick Share 等で Android に移します。Files などから通常モードの Chrome で開きます。
2. 読値のみの枠で「±」を押して負の読値 (例: `-1.25`) を入力・確認し、「保存済み」の表示を待ちます。差分方式の枠には「±」が表示されないことを確認します。
3. Chrome を終了・再起動し、同じ HTML を同じ経路で開き直します。負の読値と確認済み状態が復元されることを確認し、MR1 または結果 JSON を出力して PC 側で取り込みます。
4. 端末、Android・Chrome の版、ファイルの受渡し・起動経路、再起動後の復元可否と結果を、業務情報を含めずに記録してください。

#### v0.3.0 の Android 実機確認手順 (未実施)

1. PC 側で複数の場所・カテゴリ・測定定義を含む合成データを用意し、「検針順路」タブで順を変更・保存して、対象日のシートを再出力します。
2. Quick Share 等で Android に渡し、Files などから通常モードの Chrome で開きます。場所セクションとカードが設定順に表示され、「次へ」が同じ場所内の未確認枠へ進むことを確認します。
3. 入力を保存済みにして Chrome を終了・再起動し、同じ HTML を同じ経路で開き直します。入力・確認状態が復元されることを確認し、端末・Android / Chrome の版、受渡し・起動経路、順路表示・「次へ」・復元の結果を業務情報を含めずに記録します。

### メーター交換と使用量計算

1. メイン画面の「メーター交換」で場所・旧メーター・交換日時を選び、交換先を既存メーターから選択するか、その場で新規登録します。新規メーターと交換は一緒に確定します。
2. 担当者と備考、各測定定義の旧最終読値・新初期読値を入力します。旧条件を確認し、新しい割当期間の倍率・ロールオーバー値を指定します。
3. 影響をプレビューし、未完了枠・非実測完了枠の差し替え件数、旧→新の条件、交換境界の使用量を確認して確定します。入力変更や検証失敗時は再プレビューが必要です。確定時にも同じ入力と DB の状態を再検証します。
4. 交換日時以降に実測済みの旧枠がある場合は交換できません。必要に応じて利用者が「PC 直接入力・訂正」で明示的に非実測へ訂正してから交換します。旧非実測結果は差し替え済みの旧枠に残り、新しい枠へコピーされません。
5. 「交換履歴・訂正」では担当者を選び、測定定義ごとの読値と備考を訂正できます。交換日時・旧メーター・新メーターは変更できません。割当期間の計算条件を訂正する場合は「マスタ管理」の「計算条件の訂正」を使います。
6. 同期済み交換イベントを同じ `replacement_event_id` で再送する場合も、訂正できるのは測定定義ごとの読値と備考です。交換日時・旧メーター・新メーターは変更できず、読値の訂正後は交換境界と後続使用量を再計算します。

- 数値・倍率・閾値は Python では `decimal.Decimal`、DB / JSON では plain decimal 文字列とします。
- 通常の差分は `(今回値 - 前回値) × 倍率` です。ロールオーバー設定がある場合は桁あふれを補正し、
  設定のない負の差分は PC 側で異常値として拒否します。
- 最初の割当での初回実測は測定定義の読値初期値があればそれを基準とし、なければ初回使用量は 0 です。初回実測前の交換でも、旧メーターの最終使用量に読値初期値を使います。
- 倍率とロールオーバー値は測定定義とメーターの割当期間ごとに保存し、予定日時に対応する条件で計算します。
  設定誤りは対象期間全体をプレビューし、担当者・理由付きで訂正します。
- `raw_only` は差分を計算しません。
- 交換時は旧メーター最終値による使用量と新メーター初期値を記録します。
  新メーター初回は初期値を前回値とし、初期値がない場合に限り初回使用量を 0 とします。
- 旧メーターの未完了枠と非実測完了枠を `superseded` にし、結果のない新メーターの後継枠を生成します。

### スキーマ版 1 からの計算条件移行

版 1 には過去の割当期間ごとの計算条件がないため、版 2 への移行時は各測定定義の現行の倍率・
ロールオーバー値を、その測定定義のすべての既存割当へ初期値としてコピーします。
これは過去の正しい条件を復元したものではありません。移行時に既存の読値・使用量は再計算しません。
移行前の DB はバックアップします。

過去の設定資料を確認し、異なる条件の期間は次の手順で訂正してください。

1. メイン画面の確認待ち警告から「計算条件の訂正」を開くか、「マスタ管理」で同名のタブを開き、対象の測定定義と割当期間を選択します。
2. 正しい倍率・ロールオーバー値、有効な担当者、訂正理由を入力して「影響をプレビュー」を押し、対象期間の結果・交換境界への影響と検証エラーを確認します。
3. エラーがなければ「確認した内容を確定」を押します。入力変更やプレビュー後の対象変更時は再プレビューが必要です。確定時にも同一トランザクション内で再検証され、条件・訂正履歴・使用量・交換境界が更新されます。読値や元の監査情報は変更されず、訂正履歴は同じ画面で確認できます。

### 集計・CSV / PNG / JSON 出力

1. 必要に応じて「マスタ管理」→「集計式」で名称・単位・カテゴリ・周期グループ・目的・表示桁数を指定し、測定定義と 0 以外の係数を追加します。負の係数も使用できます。保存前の確認で項目・適用開始日・過去への影響を確認します。式は登録しなくても測定定義ごとの集計を表示できます。
2. 既存式は版履歴から選んで編集するか、「この項目を使って新しい版を追加」で無効化・再有効化を含む版を追加します。名称・表示桁数と版は別々に保存し、両方を変更した場合は名称・表示桁数を先に保存します。未保存の入力を破棄する操作では確認します。初版だけは過去日から登録でき、1 版だけの間は開始日と項目を訂正できます。2 版目の追加後は初版を変更できません。式の単位・カテゴリ・周期グループ・目的は作成後に変更できず、式に参照された測定定義の単位・カテゴリも変更できません。
3. メイン画面の「使用量集計」で開始日・終了日、日次 / 月次 / 暦年 / 年度、目的・カテゴリ・場所を選び、「集計を取得」を押します。終了日は含む指定です。目的の初期値は `operational` (運用) で、`billing` (請求)・`audit` (監査) は別に表示します。
4. 「表示する系列」で測定定義または式を一つ選び、グラフと期間ごとの表を確認します。読値のみ・力率など集計結果に除外理由がある測定定義は系列一覧に表示せず、集計式と使用量を計算する測定定義は表示します。一覧は編集可能なコンボボックスで、系列名・単位・ID の部分入力で候補を絞り込めます。候補にない入力は選択中の系列を変更せず、出力対象にも影響しません。期間行を選ぶと、欠測・警告・情報、式版の適用範囲、前回基準・交換境界・各項目の寄与を確認できます。確認待ちの割当がある場合は「割当条件を訂正」から担当者・理由付きの訂正へ進みます。場所をまたぐ式は、場所で絞り込んでも全項目を使って計算します。
5. 「表示系列を CSV 出力」または「グラフを PNG 出力」で保存します。既定ファイル名には選択中の系列名が含まれ、`meter_aggregation_<系列名>_<日時>.csv` または `.png` となります。ファイル名に使えない文字・制御文字と連続空白は `_` に置き換え、系列名は 40 文字までに整形します。CSV は UTF-8 BOM 付きで表示値・無丸め値・根拠明細を出力し、文字列セルの数式注入を防ぎます。表計算ソフトに数値として取り込むと無丸め値の精度が失われる場合があるため、正確に確認するには文字列として取り込んでください。

グラフは浮動小数点を使った参考表示です。縦軸はデータの最小値から最大値に合わせ、0 を強制しません。目盛り間隔は目標 5 区間 (許容 4〜10 区間) に近い `1・2・5 × 10ⁿ` とし、軸の範囲をその目盛りに合わせて広げます。値のない期間では線をつながず、描画範囲外や精度不足で値・目盛りを区別できない場合は PNG を無効にします。正確な値は表または CSV を確認してください。表示値は設定された桁数で `ROUND_HALF_UP` により丸め、保存済みの値は変更しません。取得条件や元データが変わったとき、または取得に失敗したときは古い結果を破棄します。全対象の JSON 出力は系列一覧とは独立しており、集計対象外を含む `excluded` の出力は変わりません。

**全対象の使用量集計 JSON**

1. 「使用量集計」で「全対象を JSON 出力…」を押します。表示中の期間・目的・カテゴリ・場所・系列に関係なく出力します。
2. 日・月・暦年・年度のいずれかと指定値を選び、表示された期間を確認して「保存…」を押します。未来の期間は選べません。進行中の月・年は現在業務日までの途中値、当日は締め前の可能性があります。
3. 保存先を選びます。保存先確定後に最新の DB 状態を取得し、書込・置換が完了すると保存先・実際の集計期間・件数を表示します。エラー時は保存せず通知します。

UTF-8 BOM なしの JSON 形式 v1 (`kind: "mrm-usage-aggregation"`, `v: 1`) です。出力日時・業務タイムゾーン・現在業務日、名目と実際の期間、全目的の測定定義・式ごとの値、欠測・警告・情報、式版の項目と寄与を含みます。終了日は含まない境界で、使用量・係数・寄与は丸めない decimal 文字列です。値なしは `null` で、計算済み 0・参考値・集計対象外・式未適用を `value_state` で区別します。目的や対象をまたぐ総合計・個々の検針明細は含みません。無効化済みや対象外も列挙します。業務情報を含むため、保存先や受け渡しに注意してください。詳細は[開発計画書](docs/meter_reading/ローカル検針管理アプリ開発計画書.md) 5.3.6・5.3.7 を参照してください。

### 検針履歴・CSV 出力

1. メイン画面の「検針履歴」を開き、場所・カテゴリで候補を絞って測定定義を 1 件選びます。予定枠を選択中ならその定義が初期選択されます。無効化済みの定義も切替で表示できます。
2. 開始・終了業務日を指定し、必要なら「差替え済みの枠を表示」を選んで「表示」を押します。終了日は含み、未来日は選べません。未入力・非実測も表示し、交換は旧最終と新開始の 2 行で示します。
3. 読値・前回値と出所・使用量・監査情報や行の警告を確認します。保存値を丸めたり再計算したりせず、確認待ち・警告行も保存済み使用量の単純合計に含めます。確認待ちがあれば対象を選び「計算条件の訂正」から訂正できます。訂正後や条件・元データの変更後は「表示」で再取得してください。
4. 「表示中の履歴を CSV 出力」で保存します。CSV は UTF-8 BOM 付きで、表示条件の履歴と警告コードを出力します。表計算ソフトに数値として取り込むと精度が失われる場合があるため、正確に確認するには文字列として取り込んでください。

スキーマ v5 以降は式と適用版に加え、初期割当の読値初期値を保持します。時刻列は UTC 保存、集計・予定枠・締め判定はローカルタイムゾーンの業務日を基準とします。

## データ保存先

保存先の定義は共通基盤の [paths.py](src/building_manager_mini/paths.py) に集約しています。

- データルート: `%APPDATA%\building-manager-mini`
- 共通ロック・表示設定: `app.lock`、`ui_settings.json`
- 共通設定 DB: `common\common.db`
- 検針 DB: `meter_reading\meter_reading.db`
- 業務日誌 DB: `work_log\work_log.db`
- ZIP バックアップの既定保存先: `backups\` (自動保全 ZIP は `automatic-<操作ID>.zip`)
- 新ルートの旧検針 DB を初回移行する前の保全: `backups\initial-migration-<操作ID>.db`
- 復元中の安全保全と中断復旧記録: `backups\safety\<操作ID>\`、`recovery\pending.json`
- ログ: `logs\app.log` (環境変数の有無にかかわらずデータルート配下)

`BUILDING_MANAGER_MINI_DATA_DIR` は一時保存先の指定に使います。旧変数
`METER_READING_MINI_DATA_DIR` だけが設定されている場合は、誤って実データを使わないよう起動を中止します。
環境変数をどちらも指定しない場合は旧版の既定保存先も確認しますが、新変数だけを指定した場合は旧版の既定保存先を探索しません。新しい保存先に検針 DB が既にあれば旧保存先を探索せず、DB の組を検査します。
一時的な動作確認では、次のように通常データと分離します。

```powershell
$env:BUILDING_MANAGER_MINI_DATA_DIR = Join-Path $env:TEMP ("building-manager-mini-" + [guid]::NewGuid().ToString('N'))
uv run python -m building_manager_mini
```

Linux の指定例:

```sh
export BUILDING_MANAGER_MINI_DATA_DIR="$HOME/.local/share/building-manager-mini-test"
uv run python -m building_manager_mini
```

### バックアップ・復元

1. アプリ選択画面の「バックアップ・復元」か、検針画面の「ファイル」→「バックアップ・復元」を開きます。
2. 作成する場合は「ZIP バックアップを保存」で保存先を選びます。既定名は UTC 時刻の `backup-YYYYMMDD-HHMMSS.zip` です。既存ファイルは上書きされません。ZIP には `manifest.json`・共通設定 DB と、作成済みの場合は検針 DB・業務日誌 DB が含まれます。DB ごとの状態・スキーマ・内容を検査し、必要な空き容量がない場合は作成を開始しません。表示設定 `ui_settings.json`、ログ、ロックは含みません。
3. 復元する場合は利用者用または自動保全の ZIP を選び、「復元候補を検査」でスキーマ版・データ件数・警告・置換対象を確認します。ZIP に収録されていない現行 DB は置き換えません。保持する DB と候補の担当者参照や業務タイムゾーンに不整合があれば復元できません。復元元の変更や最終確認の取消後は再検査が必要です。
4. 「内容を確認して復元」で置換対象・自動保全先・再起動を確認して確定します。アプリは各 DB 接続を閉じ、候補を再検証し、変更前の DB を保全してから置き換えます。どちらの入口から復元しても、完了後はアプリ選択画面が開き、自動保全先を通知します。

DB の片側欠損などの異常状態でも、アプリ選択画面から ZIP 復元を利用できます。この場合、ZIP 作成は無効です。現行 DB を復元できる ZIP として保全できない場合は、操作前の DB を `backups\safety\<操作ID>\` に保持し、その場所を通知します。復元が中断した場合は、次回起動時に通常画面を開く前に復旧します。

ZIP の SHA-256 は内容の変更検出用であり、送信者認証ではありません。

#### 旧検針 DB (.db) を復元する

1. 「バックアップ・復元」で旧 v1〜v6 の検針 DB、旧版の単体バックアップ、または初回移行時の `initial-migration-*.db` を選び、「復元候補を検査」を押します。原本は変更しません。v7 以降は単体 `.db` ではなく ZIP を指定してください。
2. 系統の扱いを選びます。現行の検針 DB に移行元の系統が記録されている場合は「同じ系統として復元」を選べ、その系統の旧 ID 対応表を再利用します。違う環境の DB や現行の系統が未記録の場合は「別系統として復元」を選びます。
3. 照合先が未確定の旧担当者ごとに、既存担当者への対応付けか「新規追加」を選びます。同名でも自動で照合しません。複数の旧担当者を同じ現行担当者には対応付けられません。新規追加する氏名がほかの氏名と重複する場合は変更してください。
4. 旧 DB の業務タイムゾーンが異なる場合は採用確認が表示されます。置き換える検針 DB 以外に業務日依存データがある、または判定できない場合は採用できず、復元もできません。
5. 照合結果・置換対象・自動保全先を確認して「復元を実行」を押し、最終確認で確定します。担当者・対応表・タイムゾーンに変更がなければ検針 DB だけを置き換えます。現行 DB があれば自動保全 ZIP を作り、復元後はアプリ選択画面で完了通知を表示します。確定前に取り消しても現行 DB は変更されません。

DB の状態に異常がある場合は原則 ZIP を使います。共通 DB はあるものの新ルートに検針 DB がなく、旧保存先にだけ検針 DB がある場合は、案内された旧保存先の DB に限り単体復元できます。

## Windows 開発用 exe のビルドと検証

Windows x64 の Python と開発用依存を用意し、リポジトリのルートで実行します。
PyInstaller の `onedir` ビルドは毎回新しい `dist\pyinstaller\building-manager-mini-<ID>` を作り、
成功時に検証済み exe のパスを表示します。エラー時は今回の出力だけを削除し、
中断で `.build-in-progress` が残った出力は使用しません。
製品アイコンは `src\building_manager_mini\assets\building-manager-mini.ico` から読み込みます。
アプリ選択タイルの画像は同じフォルダーの `meter-reading.png` と `work-log.png` です。
画像を差し替えた場合は、配布物へ反映するため exe・インストーラーを再ビルドしてください。

```powershell
uv run --locked python scripts\build_windows.py
```

開発 PC では表示された exe を一時保存先で直接起動し、メイン画面の「ファイル」→
「データベースの保存先」で表示されたパスが一時保存先であることを確認します。
以下の `$exe` はビルド完了時に表示された絶対パスに置き換えてください。

```powershell
$exe = 'C:\ビルド完了時に表示されたパス\building-manager-mini.exe'
$env:BUILDING_MANAGER_MINI_DATA_DIR = Join-Path $env:TEMP ("building-manager-mini-exe-" + [guid]::NewGuid().ToString('N'))
& $exe
```

この環境変数は PowerShell セッションに残るため、確認後は必要に応じて解除してください。

一連の自動検証には PowerShell 7、操作可能な Windows デスクトップ、Playwright の Chromium が必要です。
合成データを一時領域に作成し、起動・DB パス・二重起動・起動失敗の通知・集計と Qt Charts の PNG 出力・
シート出力と Chromium・ZIP の作成と復元・自動保全 ZIP の再復元・旧 v6 単体の別系統復元と担当者追加・
v7 単体の拒否・アプリ選択画面への再起動・タイムゾーンを検証します。
空の保存先から最新スキーマの DB が作成されることも確認します。実データは使用しません。
日次・月次 PDF の診断と、GUI exe の失敗詳細ファイル、メール送付の入口がないこと、
業務日誌 DB v6 から v7 への起動時移行と Phase 6 相当 ZIP の復元も確認します。

```powershell
pwsh -NoProfile -File scripts\verify_windows_exe.ps1 -Executable $exe
```

これは開発検証用ビルドであり、配布物ではありません。
インストール後の確認、法的資産の監査、Release 自動化は未完了です。

## Windows インストーラーのビルド

**検証用・自己利用版のインストーラーとソース一式は第三者へ譲渡せず、Release に添付しないでください。**
対応ソースと通知の監査、および実データのない Sandbox / VM での実地確認は未完了です。
通常の配布用ビルドは `audit_status`・`shift_audit_status`・`sandbox_validation_status` のいずれかが `pending` の間、明示的に拒否します。
自己利用版は本人の利用に限り、Sandbox / VM での検証が完了するまで実環境に導入しません。

Windows x64 の Python 3.13.18 (python-build-standalone `20261215`)、ロック済み依存、
Inno Setup 6.7.3 と Windows 標準の .NET Framework C# コンパイラーが必要です。
OR-Tools wheel の再ビルドには固定 toolchain の Visual Studio 18.13.12514.329 /
MSVC 14.44.35207、Windows SDK 10.0.26100.0、CMake 4.1.2、Ninja 1.13.2、uv 0.11.32
も必要です。版は `packaging/ortools-build.json` と照合されます。
ビルド時は Qt 6.12.0、SQLite 3.55.0、OpenSSL 3.5.10、Expat 2.9.0、zlib 1.4、
mpdecimal 4.0.0 と依存の版も検査します。
依存ソースの初回取得にはネットワークが必要です。

OR-Tools wheel の専用 CI は PR 時に自動実行せず、必要な場合に GitHub Actions の
「SH Phase 6 OR-Tools wheel 検証」を手動実行します。成果物は検証記録用であり、配布には使用しません。

```powershell
uv sync --locked
uv run --locked python scripts\fetch_dependency_sources.py
uv run --locked python scripts\build_ortools_wheel.py --output-dir C:\ortools-wheel

# 自前 OR-Tools wheel を開発用 .venv に上書きせず、配布専用環境で検証する
$wheel = "C:\ortools-wheel\ortools-9.15.6755-cp313-cp313-win_amd64.whl"
$env:UV_PROJECT_ENVIRONMENT = Join-Path $PWD "dist\sh-phase6-distribution-venv"
uv sync --locked
uv pip install --no-deps --python "$env:UV_PROJECT_ENVIRONMENT\Scripts\python.exe" $wheel
uv run --locked --no-sync python scripts\build_distribution.py --verification-only `
  --ortools-wheel $wheel `
  --ortools-build-manifest C:\ortools-wheel\ortools-build-manifest.json
# または、本人の利用に限る自己利用版
uv run --locked --no-sync python scripts\build_distribution.py --personal-use `
  --ortools-wheel $wheel `
  --ortools-build-manifest C:\ortools-wheel\ortools-build-manifest.json
```

取得時に固定一覧・`uv.lock` と pydantic-core の `Cargo.lock` に基づき、
依存ソース候補の SHA256 を照合します。既存ファイルが不一致なら上書きせず中止します。
ソース、実行ファイル、ライセンス等の許可リストと業務データの混入を検査し、
成功時は毎回新しい `dist\distribution\building-manager-mini-<版>-<種別>-<ID>` に
インストーラー、ソース ZIP、構成一覧と `SHA256SUMS.txt` を出力します。
種別は `verification` または `personal-use` で、両オプションは同時に指定できません。
自己利用版はファイル名・構成一覧・インストーラー画面で検証用と区別します。
失敗時は今回の出力だけを削除し、中断マーカーの残る成果物は使用しません。
SHA256 は破損・変更検出であり、発行者の認証ではありません。
版数は `pyproject.toml` から取得し、検証用インストーラーのファイル名と画面に
「検証用」を表示します。PyInstaller も今回のビルド内で新規に実行し、
導入済み OR-Tools のネイティブファイルと wheel・ビルド記録・配布 exe の SHA-256 を照合します。
DLL 読込順の診断は `uv run --locked --no-sync python scripts\diagnose_shift_dll_coexistence.py` で実行します。
過去の出力や未完了マーカーの残る出力はインストーラーに使用しません。
既定の場所に Inno Setup がない場合は `--inno-compiler 'C:\...\ISCC.exe'` で指定します。
指定先のインストール登録版が 6.7.3 でなければビルドを中止します。

旧版検出・アンインストール誘導は実装済みですが、Sandbox / VM での動作は未検証です。
インストール先は `%LOCALAPPDATA%\Programs\building-manager-mini` です。
起動はショートカットまたは直下の `building-manager-mini.exe` を使い、
内部の `app\building-manager-mini.exe` を直接起動しません。
ランチャーは本体の読み込み前から共有ガードを取得し、
インストーラー・アンインストーラーは同じガードを排他取得する設計です。
ガードは `%LOCALAPPDATA%\building-manager-mini\installation.guard` にあり、
`BUILDING_MANAGER_MINI_DATA_DIR` で指定する DB 保存先とは独立しています。
実 Windows API で競合を検証しましたが、インストーラー自体の実行は未検証です。
アンインストールは DB・バックアップ・ログを削除しない設計です。

現時点では libffi の実ビルドコミット、pydantic-core の Rust 依存・標準ライブラリと
バイナリの対応、Qt の対応ソース、Microsoft 製コンポーネントの再配布条件を確認できていません。
Rust の通知候補には `r-efi` の `AUTHORS` と、`wit-bindgen-rt` の crate に記録された
上流コミットのライセンス原文を収録し、後者の Rust ソースも照合しますが、
実際のビルド対象と必要な通知の個別確認は未完了です。
一式の内容や候補の取得だけでは法的要件の充足とは扱いません。
具体的な監査手順と記録項目は
[第三者ソフトウェア・対応ソース監査手順](packaging/LICENSING_AUDIT_PROCEDURE.md)を参照してください。
SH-Phase 6 で追加した依存・ネイティブ資産についても `shift_audit_status: pending` です。
シフト関連の最終ライセンス照合・Microsoft runtime の再配布条件・対応ソースとの実バイナリ対応が
完了するまで、検証用・自己利用版は第三者へ渡さず、タグや Release を作成しません。

インストール・初回起動・同版 / 異版更新・起動中の更新 / 削除・データ保持・
インストール後の復元 / 再起動・オフライン通知・ソースからの再ビルドは、
実データのない Sandbox / VM で確認してください。開発 PC では既定保存先で
インストールや復元後の再起動を行いません。

### Sandbox / VM への持ち込み準備 (BM-Phase 7)

以下は検証の準備であり、実際の Sandbox / VM 検証は未実施です。
変更後の exe を含む新しい自己利用版をビルドし、`SHA256SUMS.txt` と照合してください。
PR ④ のビルドは、その後の変更を含まないため使いません。
Sandbox / VM に持ち込むのは次だけです。

- 新しい自己利用版インストーラー・`SHA256SUMS.txt`・構成一覧。
- 旧 v0.3.0 検証用インストーラー・その `SHA256SUMS.txt`・構成一覧。
- 下記で新規作成した合成 DB と合成写真のみ。実 DB・実バックアップ・ログ・実際の写真は含めない。

旧インストーラーは検証用であり、Sandbox / VM 内だけで実行し、第三者へ渡しません。
記録済み成果物がある場合は `dist\distribution\meter-reading-mini-verification-049fa508784d420ba9761e0fbbb21c82\`
の `meter-reading-mini-0.3.0-verification-setup.exe` を使えます。
SHA256 が `ad05100931ff5eeb8708e427265053d6bfd2bdea1a7b2ee2d7311e4a201ed452` に
一致し、同じ成果物の `SHA256SUMS.txt` 全項目も一致することを確認してください。
存在しない場合は、隔離した別コピーのコミット `c53365d86ac5b081aebea6a442361d9bdd2e9204` から再ビルドします。
現在の作業ツリーや実データは変更しません。ビルド環境・依存の準備にはネットワークが必要です。

```powershell
$legacySource = Join-Path $env:TEMP ("meter-v030-source-" + [guid]::NewGuid().ToString('N'))
git clone --no-hardlinks --no-checkout . $legacySource
git -C $legacySource switch --detach c53365d86ac5b081aebea6a442361d9bdd2e9204
Push-Location $legacySource
try {
    uv sync --locked
    uv run --locked python scripts\fetch_dependency_sources.py
    uv run --locked python scripts\build_distribution.py --verification-only
} finally { Pop-Location }
```

各コマンドが成功したこと、生成された構成一覧の版が `0.3.0`・種別が
`local-verification` であることと、`SHA256SUMS.txt` の全項目を確認してください。
既存成果物とはハッシュが異なり得るため、新しい構成一覧・ハッシュを一緒に持ち込みます。
ビルドを中断した成果物は使いません。

旧版からの移行には **旧版のスクリプト**で作った v6 の合成 DB を使います。
現在のスクリプトが作る新スキーマの DB を旧版に渡してはいけません。
上記の旧ソースを使うか、同じコミットの隔離コピーを用意して実行します。

```powershell
$legacyData = Join-Path $env:TEMP ("meter-v030-sample-" + [guid]::NewGuid().ToString('N'))
Push-Location $legacySource
try {
    uv run --locked python scripts\create_manual_test_data.py --data-dir $legacyData --days-back 30 --measured-percent 100
} finally { Pop-Location }
```

旧 DB も SQLite のバックアップ API で、持ち込み用の整合したコピーにします。

```powershell
$legacyStage = Join-Path $env:TEMP ("meter-v030-transfer-" + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $legacyStage | Out-Null
$legacySnapshotScript = @'
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

source, target = map(Path, sys.argv[1:])
with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as reader:
    with closing(sqlite3.connect(target)) as writer:
        reader.backup(writer)
        if writer.execute("PRAGMA user_version").fetchone() != (6,):
            raise RuntimeError("旧検針 DB のスキーマ版が v6 ではありません。")
        if writer.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise RuntimeError("旧検針 DB の整合性検査に失敗しました。")
'@
$legacySnapshotScript | uv run --locked python - (Join-Path $legacyData 'meter_reading.db') (Join-Path $legacyStage 'meter_reading.db')
if ($LASTEXITCODE -ne 0) { throw '旧 DB の持ち込み用コピーを作成できませんでした。' }
```

持ち込むのは `$legacyStage\meter_reading.db` だけです。
旧アプリを Sandbox / VM にインストールし、起動していない状態で、空の旧既定保存先
`%APPDATA%\meter-reading-mini\meter_reading.db` に配置します。既存 DB があれば上書きせず、
実データのない新しい Sandbox / VM を使ってください。旧アプリの画面で内容を確認して
バックアップし、DB とバックアップのハッシュを記録したうえで移行検証を始めます。

業務日誌の写真確認には、現在のソースで別の一時ディレクトリに合成データを作成します。

```powershell
$photoData = Join-Path $env:TEMP ("work-log-photo-sample-" + [guid]::NewGuid().ToString('N'))
uv run --locked python scripts\create_work_log_photo_test_data.py --data-dir $photoData
```

スクリプト終了後も SQLite の `-wal` / `-shm` が残る場合があるため、DB ファイルの単純コピーはしません。
次の手順で SQLite のバックアップ API により、持ち込み用の新しいフォルダーへ整合した DB と合成画像を作ります。

```powershell
$photoStage = Join-Path $env:TEMP ("work-log-photo-transfer-" + [guid]::NewGuid().ToString('N'))
$snapshotScript = @'
import shutil
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

source, target = map(Path, sys.argv[1:])
target.mkdir()
for parts in (("common", "common.db"), ("work_log", "work_log.db")):
    original, snapshot = source.joinpath(*parts), target.joinpath(*parts)
    snapshot.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(original.as_uri() + "?mode=ro", uri=True)) as reader:
        with closing(sqlite3.connect(snapshot)) as writer:
            reader.backup(writer)
            if writer.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                raise RuntimeError(f"DB の整合性検査に失敗しました: {snapshot}")
shutil.copytree(source / "manual-photo-samples", target / "manual-photo-samples")
'@
$snapshotScript | uv run --locked python - $photoData $photoStage
if ($LASTEXITCODE -ne 0) { throw '持ち込み用データを作成できませんでした。' }
```

持ち込むのは `$photoStage\common\common.db`・`$photoStage\work_log\work_log.db` と
`$photoStage\manual-photo-samples\` 内の 3 画像だけです。
これらは独立した合成データであり、旧検針の移行先とは混ぜません。
Sandbox / VM の別フォルダーに同じ構造で置き、`BUILDING_MANAGER_MINI_DATA_DIR` に
そのフォルダーを指定して検証します。終了後は環境変数を解除し、移行検証には既定保存先を使います。

インストール後の PDF 診断は、Sandbox / VM の PowerShell で次のように実行できます。
出力先には新規の書込可能な空フォルダーを使い、診断は架空の固定データだけで実行します。
ランチャーを含む変更後のインストーラーが必要です。

```powershell
$exe = Join-Path $env:LOCALAPPDATA 'Programs\building-manager-mini\building-manager-mini.exe'
$pdfTest = Join-Path $env:TEMP ("pdf-check-" + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $pdfTest | Out-Null
$daily = Join-Path $pdfTest 'daily.pdf'
$monthly = Join-Path $pdfTest 'monthly.pdf'
$p = Start-Process -FilePath $exe -ArgumentList @('--diagnose-pdf', "`"$daily`"") -PassThru -Wait
$p.ExitCode
$p = Start-Process -FilePath $exe -ArgumentList @('--diagnose-pdf', "`"$monthly`"", '--monthly') -PassThru -Wait
$p.ExitCode
```

各終了コードが 0 で PDF が作られることを確認します。失敗時は終了コードと、
指定した PDF パスに `.error.txt` を付けた UTF-8 ファイルを確認します。
詳細ファイルを作れない保存先では詳細を記録できないため、必ず書込可能なフォルダーを指定します。
失敗詳細を意図的に確認するには、同じフォルダーに `failure.pdf` という**ディレクトリ**を作り、
それを出力先に指定します。終了コード 1 と隣の `failure.pdf.error.txt` を確認します。

```powershell
$failure = Join-Path $pdfTest 'failure.pdf'
New-Item -ItemType Directory -Path $failure | Out-Null
$p = Start-Process -FilePath $exe -ArgumentList @('--diagnose-pdf', "`"$failure`"") -PassThru -Wait
$p.ExitCode
Get-Content -LiteralPath "$failure.error.txt" -Encoding utf8
```

### Sandbox / VM での確認項目 (未実施)

1. 実データのない Windows 10 / 11 x64 の隔離環境に成果物をコピーし、
   `SHA256SUMS.txt` の各ハッシュを `Get-FileHash -Algorithm SHA256` と照合する。
   別バージョン更新用の検証ビルドは、版数が整合する別の隔離したソースコピーから作る。
2. 検証用インストーラーでユーザー単位にインストールし、ショートカットから起動する。
   画面の「データベースの保存先」で既定のユーザーデータ領域を確認し、
   読値初期値と検針スケジュールを指定した測定定義を含む合成マスタ・検針結果を登録して
   バックアップする。
3. アプリを起動したまま同版インストーラーとアンインストーラーを実行し、
   それぞれ拒否されてプロセスが強制終了せず、データが保持されることを確認する。
   アプリ終了後に同版再インストールと別バージョン更新を行い、データ保持を確認する。
4. インストール済みアプリでバックアップを復元し、保全バックアップの作成、
   別プロセスへの再起動、復元後のデータと保存先を確認する。
5. ネットワークを切ってインストール済みのライセンス・第三者通知を参照する。
   その後、対応ソース ZIP を展開して別の隔離ディレクトリから再ビルドする。
   ビルド用ツール・依存の準備にネットワークが必要な場合は再接続する。
6. アンインストール後に DB・バックアップ・ログが残ることを確認する。
7. 各結果、Windows 版、インストーラーの版、確認日時と不具合を記録する。
   法的監査と全項目の成功を確認するまでは配布状態を変更しない。

v0.2.0 の追加確認として、実データのない Sandbox / VM に v0.1.1 の検証用
インストーラーを入れ、合成データを登録・バックアップした後、v0.2.0 に更新して
データが保持されることを確認してください。交換を含む測定定義の履歴を表示し、
旧最終・新開始の 2 行と CSV 出力を確認します。アンインストール後も DB・バックアップ・
ログが残ることを確認し、結果を記録してください。これらの実地確認は未実施です。

v0.2.1 の追加確認は、検証用インストーラーのビルド後に実データのない Sandbox / VM
で行います。v0.2.0 をインストールし、日付オフセットを含むスケジュールと前業務日の
実測値を含む合成データを登録・バックアップしてから v0.2.1 に更新し、データ保持を
確認してください。対象業務日のシートを出力し、予定日・検針時間のタブ、カードと
前回実測の参照元日時、先行枠入力の引き継ぎを確認し、結果を取り込んでプレビューの
予定日時・前回値日時と確定結果を確認します。アンインストール後も DB・バックアップ・
ログが残ることを確認し、環境・版数・日時・結果を記録してください。未実施です。

v0.2.2 の追加確認は、検証用インストーラーのビルド後に実データのない Sandbox / VM
で行います。v0.2.1 をインストールし、複数目的・無効化済み定義・集計対象外定義・
版切替のある式・交換境界を含む合成データを登録・バックアップしてから v0.2.2 に
更新し、データ保持を確認してください。日・月・暦年・年度をそれぞれ JSON 出力し、
全対象・目的別の値や式版の寄与、値なし・途中値を確認します。アンインストール後も
DB・バックアップ・ログが残ることを確認し、環境・版数・日時・結果を記録してください。
これらの実地確認は未実施です。

**v0.2.3 の追加確認手順 (未実施)**。検証用インストーラーで、実データのない Sandbox / VM で行ってください。

1. 新規インストールと初回起動を確認します。更新確認はこれとは別の隔離環境または初期状態に戻した環境で、v0.2.2 に読値のみ・差分方式の合成データを登録し、バックアップを取って行います。アプリを終了して v0.2.3 に更新し、初回起動後に更新前の履歴が残っていることを確認します。
2. 読値のみの枠に PC から負数を入力して履歴に表示されること、差分方式の負数と両方式の負のゼロが拒否されることを確認します。別の未入力枠のシートを再出力し、「±」で負数を入力・確認して、結果を PC に取り込みます。
3. 負の読値を含む DB をバックアップ・復元し、再起動後も同じ値が表示されることを確認します。アンインストール後に DB・バックアップ・ログが残ることを確認し、環境・版数・日時・結果を記録してください。

**v0.3.0 の追加確認手順 (未実施)**。検証用インストーラーで、実データのない Sandbox / VM で行ってください。

1. 新規インストール・初回起動を確認します。更新確認は隔離環境で v0.2.3 (スキーマ v5) の合成データとバックアップを用意し、v0.3.0 に更新して v6 へ移行した後もデータが保持されることを確認します。
2. 複数の場所・カテゴリ・測定定義を含む合成データで順路を変更・保存し、再起動後も順が保たれること、出力した HTML で表示順と同じ場所内の「次へ」が反映されることを確認します。結果を PC に取り込み、バックアップ・復元後も順路が保たれることを確認します。
3. アンインストール後も DB・バックアップ・ログが残ることを確認し、環境・版数・日時・結果を記録してください。旧版で v6 の DB・バックアップを開く・復元する確認は行わず、ダウングレード非対応を記録します。

## Windows 配布・ライセンス方針

備品在庫管理アプリと同じく、今後の配布に次の運用を適用します。

現在の 0.5.0 はシフト管理を同梱した検証用・自己利用版です。`audit_status`、
`shift_audit_status`、`sandbox_validation_status` は `pending` で、通常の `release` ビルドは拒否されます。
共通依存監査・シフト依存監査と Release 自動化の承認が完了するまで、タグ・Release を作成せず、
成果物を第三者へ譲渡しません。Sandbox での技術検証結果は法的監査や配布承認を意味しません。

- リリースタグは `v<版数>` / `v<版数>-rc<N>` とし、基本版数を `pyproject.toml` と一致させます。
- タグは `main` に含まれるコミットに付け、push 前に利用者の確認を得ます。
- Release は下書きで作成し、公開は手動とします。
- インストーラー、アプリと必要な依存の対応ソース、構成一覧、各ファイルの SHA256 を同じ Release に添付します。
- インストール前に SHA256 を照合します。失敗したビルドや過去の出力を今回の成果物として配布しません。
- 自作コードは MIT、Qt Charts を含むアプリ全体は GPLv3 で配布する方針です。
  ライセンス本文・第三者通知・対応ソース提供を配布開始までに監査します。
  Qt / PySide6 の全モジュールを一律に LGPL とみなしません。
- バイナリ提供中は対応ソースも保持し、GitHub 自動生成 ZIP や上流 URL の案内だけで代用しません。
- アンインストールではデータ・ログを保持する設計とします。完全削除はバックアップ後に利用者が手動で行います。
- インストール・更新・復元後の再起動・既定保存先の検証は、実データのない Sandbox / VM で行います。
  開発 PC では一時保存先を設定して exe を直接起動し、表示される DB パスを確認します。

## ディレクトリ構成と主なモジュール

```text
.
├── README.md
├── .github/
│   └── copilot-instructions.md
├── docs/
│   ├── building_manager/
│   │   ├── 業務日誌アプリ要件定義.md
│   │   └── implemented/
│   │       ├── BM-Phase2_共通設定DB作業計画.md
│   │       └── BM-Phase3_業務日誌基本作業計画.md
│   ├── meter_reading/
│   │   ├── archive/
│   │   ├── implemented/
│   │   ├── フェーズ5_集計・バックアップ・配布計画.md
│   │   └── ローカル検針管理アプリ開発計画書.md
│   └── work_log/
│       ├── 業務日誌開発計画書.md
│       └── implemented/
├── pyproject.toml
├── uv.lock
├── packaging/
│   └── building_manager_mini.spec
├── scripts/
│   ├── build_windows.py
│   └── verify_windows_exe.ps1
├── src/
│   ├── building_manager_mini/
│   │   ├── __main__.py
│   │   ├── entrypoint.py
│   │   ├── launcher.py
│   │   ├── paths.py
│   │   └── settings.py / ui/
│   └── meter_reading_mini/
│       ├── __main__.py
│       ├── app.py
│       ├── config.py
│       ├── restart.py
│       ├── core/
│       ├── db/
│       └── ui/
└── tests/
    ├── building_manager_mini/
    └── meter_reading_mini/
```

以下の `core/`・`db/`・`ui/` は `src/meter_reading_mini/` 配下です。

| ファイル / ディレクトリ | 役割 |
| --- | --- |
| `src/building_manager_mini/entrypoint.py` | 共通起動・アプリ登録を組み立て |
| `src/building_manager_mini/launcher.py` | アプリ選択と切替を統括 |
| `src/building_manager_mini/paths.py` | 全アプリの保存先を解決 |
| `src/building_manager_mini/core/backup_restore_service.py` | 共通 ZIP バックアップ・復元 Service |
| `src/building_manager_mini/ui/backup_restore_dialog.py` | 共通バックアップ・復元画面 |
| `src/building_manager_mini/db/backup_bundle*.py` | ZIP の作成・候補検査・組復元 |
| `src/meter_reading_mini/app.py` | 検針アプリの起動アダプターを組み立て |
| `src/meter_reading_mini/config.py` | 共通保存先 API の後方互換 |
| `src/meter_reading_mini/restart.py` | 実行形態に応じた再起動と起動完了の確認 |
| `packaging/building_manager_mini.spec` | Windows x64 exe の実行時資産と `tzdata` の同梱設定 |
| `scripts/build_windows.py`・`scripts/verify_windows_exe.ps1` | 開発用 exe の新規ビルドと一時保存先での実行検証 |
| 各 `__init__.py` | `meter_reading_mini`・`core`・`db`・`ui` を Python パッケージとして定義 |
| `core/contract_models.py` | Enum、DTO、Decimal 文字列等のデータ契約 |
| `core/aggregation_contracts.py` | 集計式・版・項目の契約と共通検証 |
| `core/aggregation_export_contracts.py` | 全対象集計の出力期間・スナップショットの契約 |
| `core/aggregation_formulas.py` | 集計式の登録・版管理 |
| `core/aggregation_json.py` | 全対象の集計スナップショットから JSON を組立 |
| `core/errors.py` | 業務例外の基底型と共通例外 |
| `core/logging_config.py` | ローテーション付きログの設定 |
| `core/measurement_definition_service.py` | 測定定義の業務操作・入力検証 |
| `core/meter_master_service.py` | 物理メーターの業務操作・入力検証 |
| `core/meter_reading_sync_repositories.py` | Repository Protocol と入出力レコード |
| `core/meter_reading_sync.py` | 検針結果・交換イベントの保存処理 |
| `core/decimal_arithmetic.py` | Decimal の丸めなし加減算・乗算 |
| `core/mobile_reading.py` | MR1 結果テキスト / JSON の検証と同期要求への変換 |
| `core/mobile_reading_import.py` | スマホ結果の差分プレビュー・再検証・一括確定 |
| `core/mobile_reading_sheet.py` | 検針シートの枠・前回値・単一 HTML 生成 |
| `core/monthly_reading_dates.py` | 月次・隔月の月別検針日登録・取消と予定枠再構成 |
| `core/mobile_reading_assets/` | HTML に内包する検針画面の CSS / JavaScript |
| `core/previous_reading.py` | 予定枠ごとの前回値と交換境界の判定 |
| `core/reports.py` | 測定定義・式の期間集計、版別明細と出力スナップショット |
| `core/reading_signature.py` | 監査用 SHA-256 署名の生成・検証 |
| `core/reading_write_orchestration.py` | 保存前の履歴照合、交換境界適用、後続値の再計算 |
| `core/reading_route.py`・`core/reading_route_service.py` | 検針順路の順位計算・設定保存 |
| `core/schedule_settings.py` | 周期・検針枠等のスケジュール設定 |
| `core/staff_service.py` | 担当者の業務操作・入力検証 |
| `core/startup_preparation.py` | 起動時の既定値投入、予定枠補完、自動クローズ |
| `core/timeutil.py` | 現在時刻の取得、UTC とローカル時刻の変換 |
| `core/timezone_settings.py` | タイムゾーン・業務日付・予定日時の計算 |
| `core/usage_delta_calculation.py` | Decimal による丸めなし使用量差分・ロールオーバー計算 |
| `core/work_package_download.py` | 予定枠の補完生成と検針用データの構築 |
| `db/connection.py` | sqlite3 接続、PRAGMA 設定、トランザクション管理 |
| `db/schema.sql` | SQLite のテーブル・制約定義 |
| `db/schema_v8.sql` | スキーマ v8 の固定 DDL |
| `db/schema_v7.sql` | スキーマ v7 の固定 DDL |
| `db/schema_v5.sql` | スキーマ v5 の固定 DDL |
| `db/schema_v3.sql` | スキーマ v3 の固定 DDL |
| `db/migrations.py` | スキーマの移行と版別検査 |
| `db/integrity.py` | 復元候補の業務整合性検査 |
| `db/repositories.py` | 標準 `sqlite3` による Repository 実装 |
| `db/bootstrap_seeds.py` | DB の既定設定の初期投入 |
| `db/backup.py` | SQLite バックアップ関連処理 |
| `ui/single_instance.py` | QLockFile による多重起動防止 |
| `ui/display_settings.py` | フォント・文字サイズ等の表示設定 |
| `ui/dialogs/` | 集計 JSON・スマホ検針・PC 直接入力・交換・マスタ管理・設定のダイアログ |
| `ui/widgets/` | スケジュール編集・マスタ管理・計算条件訂正・集計ダッシュボードの画面部品 |
| `ui/widgets/monthly_reading_date_page.py` | マスタ画面の月別検針日タブ |
| `ui/dialog_placement.py` | ダイアログの画面内配置 |
| `ui/error_handling.py` | 業務例外・予期しない例外の UI 通知 |
| `ui/csv_export.py` | CSV 等のファイル出力ダイアログ |
| `ui/aggregation_export.py` | 集計系列の CSV・全対象 JSON とグラフの PNG 出力 |
| `tests/` | コア業務ロジック、DB、UI 共通部品の自動テスト |

`core/` は純 Python の業務ロジック、`db/` は SQLite 永続化、`ui/` は PySide6 の UI 共通部品を配置します。`db/repositories.py` が標準 `sqlite3` Repository を実装しています。旧 SQLAlchemy 参考資産は統合テスト成功後に削除済みです。

## 開発フェーズ

| フェーズ | 状況 | 主な対象 |
| --- | --- | --- |
| Phase 0 | 完了 | リポジトリ骨格・共通基盤・品質ゲートの整備 |
| Phase 1 | 完了 | 標準 sqlite3 Repository と既存コア業務ロジックの統合 |
| Phase 2 | 完了 (2026-10-28) | 単一 HTML 検針シート・途中保存・MR1 / JSON パーサと DB 同期のブラウザ往復テスト |
| Phase 3 | 完了 (2026-11-01、両 OS 必須 CI 成功・PR #29 merge 済み) | メイン画面・マスタ・設定・PC 直接入力・交換 UI |
| Phase 4 | 完了 (2026-11-04、両 OS 必須 CI 成功・PR #34・#35 merge 済み) | スマホ検針ダイアログ・プレビュー・一括確定 |
| Phase 5 | 一時クローズ (2026-11-27。正式完了ではなく、未完了事項を保留) | 正式完了条件は維持。未完了項目と配布禁止の扱いは [Phase 5 計画](docs/meter_reading/フェーズ5_集計・バックアップ・配布計画.md) を参照 |
| Phase 5a | 実装・自動テスト・自動操作・PR #38 の両 OS 必須 CI は確認済み。人手による通し確認は未実施 | 集計式・版管理・期間集計・ダッシュボード・CSV / PNG |
| Phase 5b | 画面・復元・Python / exe 再起動を実装・自動検証済み。PR #39 の両 OS 必須 CI は確認済み | バックアップ・復元 UI、候補検査・移行、安全な置換・再起動。インストール後の検証は 5c-2 |
| Phase 5c | 開発用 exe・検証用インストーラーのビルドを確認済み。監査・インストール検証・Release は未完了 | Windows 配布、ライセンス・対応ソース、Release 下書き自動作成 |

成果物と完了条件は開発計画書 8 章を参照してください。資産の同梱だけで各フェーズの完了とは扱いません。
次の優先作業は業務日誌・備品在庫管理アプリ等との統合です。具体的な要件・範囲は別途計画し、Phase 5 の保留事項を完了扱いにしません。
Phase 2 の完了条件は Playwright によるブラウザ検証までです。Android 実機確認は Phase 4 で実施し、端末・OS・Chrome・起動経路と確認結果を開発計画書に記録しています。

## commit / PR / merge 方針

備品在庫管理アプリと同じ方針を適用します。

- `main` は常にテスト成功状態を保ち、`feature/<フェーズ>-<内容>` ブランチで作業します。
- `main` へ直接 push せず、feature ブランチを push して PR を作成し、CI 成功後にマージします。
- 必須チェック `test (windows-latest)`・`test (ubuntu-latest)` と `main` のブランチ保護は設定済みです。
  workflow やジョブ名を変更するときは、必須チェック名も同時に更新します。
- コミットは Conventional Commits (`feat:`、`fix:`、`test:`、`docs:`、`refactor:` 等) に従い、
  メッセージ本文・UI テキスト・ドキュメント・コード内コメントは日本語を使います。
- 新機能・仕様変更は実装計画書を作成し、検証済みタスクにチェックを入れます。
  完了時に正本へ確定仕様を統合し、作業用計画書を `docs/<アプリ>/implemented/` へ移して凍結します
  (検針アプリの文書基点は `docs/meter_reading/` です)。
