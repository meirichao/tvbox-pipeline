# tvbox-source-pipeline

TVBox / FongMi 订阅源「自动找源 + 测活 + 发布」流水线。每周一自动跑一遍，把还活着的苹果CMS 采集站写回固定地址，客户端只需订阅一次，地址永远不用改。

## 产出

| 文件 | 用途 |
|---|---|
| `tvbox.json` | 标准 TVBox 格式，FongMi/影视TV、影视仓、TVBox 等安卓端用这个 |
| `tvbox-desktop.json` | TVBox Desktop 专有的 `tvbox-desktop/1` 格式，桌面端用这个 |
| `report.md` | 每次测活的明细报告（哪个站活、哪个死、为什么死） |

两份文件里的站点是同一批：列表返回合法 JSON 且有数据、详情能解析出播放地址的才算活；搜索只加分不淘汰（大量站对脚本请求返回 403 限流）。

## 部署（5 步，全在网页上做，不用装 git）

1. 在 GitHub 新建一个仓库，名字随意（示例用 `tvbox-pipeline`），**Public**，不要勾选任何初始化文件。
2. 把本目录里所有文件按原样上传（网页上「Add file → Upload files」，把整个文件夹拖进去；注意 `.github/workflows/` 这一层目录必须保留，否则 Actions 不会跑）。
3. 进仓库 `Settings → Actions → General`，把 **Workflow permissions** 选成 **Read and write permissions** 并保存（不然自动提交会失败）。
4. 进 `Actions` 页，点 `refresh-tvbox-sources` → `Run workflow` 手动跑一次。第一次大概 1～3 分钟，跑完仓库里会出现/更新 `tvbox.json`、`tvbox-desktop.json`、`report.md`。
5. 之后每周一北京时间 10:30 自动跑，跑完自动提交，失败（比如全部源都死了）就不会提交，旧结果保留。

## 订阅地址（固定不变）

把 `<你的用户名>` 和 `<仓库名>` 换成实际的：

```
TVBox Desktop（桌面端，设置→配置源→填地址）
https://ghproxy.net/https://raw.githubusercontent.com/<你的用户名>/<仓库名>/main/tvbox-desktop.json

FongMi / 安卓 TVBox（配置地址）
https://ghproxy.net/https://raw.githubusercontent.com/<你的用户名>/<仓库名>/main/tvbox.json
```

直连 `raw.githubusercontent.com` 在国内大部分网络会失败，所以上面加了 `ghproxy.net` 前缀（本机实测可用）。如果哪天镜像挂了，换成：

```
https://cdn.jsdelivr.net/gh/<你的用户名>/<仓库名>@main/tvbox.json
```

## 加源 / 改参数

编辑 `config/sources.json`：

- `sites` 里加一条 `{ "key": "xxx", "name": "某资源", "api": "https://xxx/api.php/provide/vod" }` 即可，key 不能重复。
- `searchKeyword`：搜索测活用的关键词，默认「流浪地球」。
- `remoteLists`：外部清单地址（会自动套 `mirrorPrefix`），仓库作者更新清单后你这边也会跟着变多。
- `mirrorPrefix`：拉远端清单用的镜像前缀，默认 `https://ghproxy.net/`。

命令行也能自己跑（本地要有 Python 3.9+）：

```
python scripts/refresh.py --top 8 --timeout 12
```

`--top` 是最多保留几个站。站点越少越稳，建议 6～8 个。

## 注意事项

- 这类公开采集站的存活率很低，脚本能保证「死的自动剔除、活的自填补」，但保证不了「一直有源可用」——全灭的那周会保留上一次的结果。
- 只看 `report.md` 就知道哪些站该删；连续几周都是 `list-fail` 的，可以顺手从 `config/sources.json` 里删掉。
- 安全提醒：不要往 `sites` 里加来源不明的、带 `ext`/`spider` 字段的配置，TVBox 类客户端会执行配置里的 JS 解析器。
- 内容版权归各采集站所有，本项目只做「接口是否可连通」的技术检测，不托管、不存储任何影视内容。
