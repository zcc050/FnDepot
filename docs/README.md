# 文档索引

| 文件 | 内容 |
| --- | --- |
| [`MAINTAINING.md`](MAINTAINING.md) | 维护手册：目录与角色、版本号规则、一次发版的标准动作、构建机限制、**各应用特有点（踩过的坑）**、新增一个应用 |
| [`PACKAGING.md`](PACKAGING.md) | `.fpk` 安装包的格式契约（manifest 字段、cmd 生命周期脚本、`config/resource` 的 docker-project 声明、目录布局）；`scripts/verify_fpk.py` 就是按它逐条校验 |
| [`t3code-ui-texts.txt`](t3code-ui-texts.txt) | 历史材料：t3code（已下线）汉化词表用的界面文案提取结果，仅作参考 |

仓库根的 [`README.md`](../README.md) 面向使用者：源地址、应用清单（以 `fnpack.json` 为准）、安装与升级。
