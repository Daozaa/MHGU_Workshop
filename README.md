# MHGU 工坊（MHGU_Workshop）

《怪物猎人 XX / GU》的 arc / mrl / tex 编辑工具，纯 Python + tkinter，不需要装额外依赖。

当前版本 **5.8.7**，附带 ArcTool。

仓库默认分支 `clean` 提供可直接运行的发布版。

## 运行

从 [Releases](https://github.com/Daozaa/MHGU_Workshop/releases/latest) 下载 `MHGU_Workshop_5.8.7_clean.zip`。解压后双击「启动工坊.bat」，也可以在 `MHGUWorkshop` 目录运行以下命令。

```bash
python MHGUWorkshop.py
```

要求 Python 3.8+（标准发行版自带 tkinter 即可，无需 pip install）。

## 功能

| 模块 | 功能 |
| --- | --- |
| arc 浏览器 | 打开 / 另存 `.arc`；条目**新增 / 改名 / 删除 / 替换**；按 magic 自动算官方 hash；大条目表自动后推数据区 |
| 材质编辑（MrlEditor） | MRL 材质、贴图槽号、参数块、着色器常量 |
| 模型与图集 | 替换 MOD 并套用独立 TEX，优先复用当前 ARC 的基础贴图路径并核对引用 |
| 平光与透明 | 平光、半透明常规材质预设和 DXT5 贴图 Alpha 调整 |
| 材质效果 | 复制 / 粘贴效果、存为预设；「透明呼吸」一键预设；动画块复制粘贴 |
| 动画时间轴 | UV1/UV2 动画、按比例改帧数、铺满总帧数、逐帧平滑、实时预览 |
| 贴图 | `.tex` 查看与导出（DXT1 / DXT5 / ATI1，含 mip / swizzle） |
| 其他 | ArcTool（批量解包/打包）、family_profiles 材质家族库 |

## 目录

```
MHGUWorkshop/     工具本体（入口 MHGUWorkshop.py）
README.md
LICENSE
```

## 已知限制

- 只测试过 Windows + Python 3.12（tkinter）
- 预设写在工具目录（`mat_effect_presets.json` / `anim_presets_user.json`），换目录会重新生成
- 修改 arc 前建议先备份

## 免责声明

非官方粉丝工具，与 CAPCOM 无关；不包含任何游戏原始资源。

## 许可

MIT，见 `LICENSE`。
