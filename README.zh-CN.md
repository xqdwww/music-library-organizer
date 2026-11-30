# Music Library Organizer · 本地曲库整理器

[English](README.md) · 简体中文 · [下载 v1.0.0](https://github.com/xqdwww/music-library-organizer/releases/tag/v1.0.0)

先预览文件会复制到哪里，再决定是否执行。整理器能按本地标签规划目录，逐轨比较不同版本的音质，规范流派，整理双语歌词。需要筛选专辑时，可以在浏览器里逐张查看候选和保护原因。

![候选审核页，展示虚构专辑与示例评分](docs/screenshots/album-review.png)

## 安装与第一次预览

需要 Python 3.11 或更新版本。以下命令适用于 macOS 和 Linux。在 Windows PowerShell 中可用 `.venv\Scripts\Activate.ps1` 激活环境。

```sh
git clone --branch v1.0.0 https://github.com/xqdwww/music-library-organizer.git
cd music-library-organizer
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
music-organizer --version
music-organizer plan ~/Music/Incoming --output plan.json
music-organizer apply plan.json --destination ~/Music/Organized
```

把示例目录改成自己的目录。最后一条命令只预览，核实结果后加 `--execute` 才会复制文件。源文件继续保留。

## 审核、标签与歌词

- **专辑审核**　`music-organizer album-prune serve --library-root ~/Music/Organized --quarantine-root ~/Music/Quarantine` 打开本机审核服务。访问 `http://127.0.0.1:8765` 查看候选。第一次使用时可先完成个人标注并启用策略；已有清理批次仍可查看。
- **标签与歌词**　用 `music-organizer tags plan` 预览流派和标签改动。写入前会保留原音频，请把日志与相邻的 `.preimages` 备份目录一起保存。歌词支持规范化、嵌入和提取。
- **比较版本**　用 `music-organizer compare 候选专辑目录 曲库目录 --output compare.json` 查看逐轨编码、时长及匹配依据。遇到不可读取的文件会标出。是否来自同一母带仍需自行判断。

[完整用法及命令参数](README.md) · [更新记录](CHANGELOG.md)
