# 気象庁日別値ページのテスト試料

## 取得した試料

以下は気象庁「過去の気象データ検索」の「日ごとの値」ページを 2026-11-27 に取得した HTML です。業務日誌アプリの自動テストはこれらのファイルだけを読み、気象庁へ接続しません。

| ファイル | 地点 | 取得 URL |
| --- | --- | --- |
| `kyoto_2026-10.html` | 京都 (官署) | <https://www.data.jma.go.jp/stats/etrn/view/daily_s1.php?prec_no=61&block_no=47759&year=2026&month=10&day=&view=> |
| `kyoto_2026-11.html` | 京都 (官署) | <https://www.data.jma.go.jp/stats/etrn/view/daily_s1.php?prec_no=61&block_no=47759&year=2026&month=11&day=&view=> |
| `kyotanabe_2026-10.html` | 京田辺 (アメダス) | <https://www.data.jma.go.jp/stats/etrn/view/daily_a1.php?prec_no=61&block_no=0598&year=2026&month=10&day=&view=> |
| `kyotanabe_2026-11.html` | 京田辺 (アメダス) | <https://www.data.jma.go.jp/stats/etrn/view/daily_a1.php?prec_no=61&block_no=0598&year=2026&month=11&day=&view=> |

## 加工試料

`processed/` の各 HTML は、隣接する 2026 年 11 月の取得試料から対象月の 28 日の行だけを削除し、BeautifulSoup で UTF-8 に再シリアライズしたものです。追加の HTTP 取得は行っていません。対象日が掲載されていない場合の判定に使用します。

品質記号、異常な見出し・日付、欠落列、メンテナンス画面などの追加ケースはテスト内で取得試料を加工して検証します。
