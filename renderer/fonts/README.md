# Fonts

本目錄預設放置 Noto Sans TC（繁體中文）靜態字型，供 `renderer/render_board.py`（SVG 模板 → `resvg-py`）使用：

- `NotoSansTC-Regular.otf`
- `NotoSansTC-Medium.otf`
- `NotoSansTC-Bold.otf`

來源：[notofonts/noto-cjk](https://github.com/notofonts/noto-cjk)（`Sans/SubsetOTF/TC/`），
授權為 SIL Open Font License 1.1。

若檔案不存在，GitHub Actions 工作流程會自動下載；也可在本機手動下載：

```bash
curl -fsSL -o NotoSansTC-Regular.otf \
  https://raw.githubusercontent.com/notofonts/noto-cjk/main/Sans/SubsetOTF/TC/NotoSansTC-Regular.otf
curl -fsSL -o NotoSansTC-Medium.otf \
  https://raw.githubusercontent.com/notofonts/noto-cjk/main/Sans/SubsetOTF/TC/NotoSansTC-Medium.otf
curl -fsSL -o NotoSansTC-Bold.otf \
  https://raw.githubusercontent.com/notofonts/noto-cjk/main/Sans/SubsetOTF/TC/NotoSansTC-Bold.otf
```

渲染器尋找字型的順序：`FONT_BOLD_PATH` / `FONT_MEDIUM_PATH` / `FONT_REGULAR_PATH` → 本目錄的
`NotoSansTC-{Bold,Medium,Regular}.{ttf,otf}` → `NotoSansTC-VF.ttf` → 系統字型
（Windows：Noto Sans TC Variable / Microsoft JhengHei；Linux：Noto Sans CJK；
macOS：PingFang）。`Medium` 找不到時會退回 `Regular` 並在 stderr 警告（不中斷產圖）。
