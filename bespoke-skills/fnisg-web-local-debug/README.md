# fnisg-web-local-debug

本地用 docker 跑 FNISG 前端（Vue2 dev，:8080）+ 后端（Flask，:8081），宿主浏览器访问 `http://localhost:8080` 操作真实网闸设备（MQTT 1883，直连为标准路径）。用于本地启动/访问 FNISG web、重启服务、排查接口、切换设备、切换系统类型（FNISG 防火墙 / FINGAPS 网闸）。

链路：浏览器 → :8080（vue devServer，`/api_1`、`/pfe` 由 proxyTable 代理）→ :8081（flask）→ 直连设备 :1883（控制侧/信息侧各一 broker）。

## 登记

| 字段 | 值 |
|------|-----|
| 收录日期 | 2026-10-27 |
| 面向产品/环境 | FINGAPS 网闸 235/236 实验网 |
| 实测状态 | 2026-10-26 全链路走通（容器→隧道→flask→dev→真机 MQTT）；直连路径 2026-10-29 实测定稿 |

（收录标准见 [bespoke-skills/README.md](../README.md)。）

## 文件

| 文件 | 内容 |
|------|------|
| SKILL.md | 主流程：第 0 步向用户确认 4 项输入（代码路径/设备 IP/DevSN/系统类型）、起容器、环境搭建（python 3.11 + node 14，debian:12 首选路径）、启动前后端，以及设备 1883 访问、DevSN 获取、系统类型切换、排错条目 |
| scripts/switch_run_mode.py | 免浏览器切换设备运行模式：`python scripts/switch_run_mode.py <设备IP>... learning\|checking`（容器 venv 跑，依赖 pycryptodome+requests；复刻前端登录加密调设备自身 `/run/switchRunMode`，不受外网 1883 断连影响；2026-11-03 实测定稿） |
| scripts/check_peer_sn.sh | 对侧 DevSN 通道排查/修复：`bash scripts/check_peer_sn.sh [对侧IP] [SSH密码] [容器名]`，装垫片并重启 flask |
| requirements.txt | 后端依赖清单（12 包，仅 Flask、paho 锁版本）；按 FNISG-python 仓库实际 import 实扫生成，上游 import 变化时重扫更新 |

## 使用

skill 自包含：脚本与依赖清单随 skill 目录挂载进容器（`-v <本skill目录>:/workspace/skill`），不往业务仓库写任何临时文件。由用户按需直接调用，不绑定开发阶段；执行细节以 [SKILL.md](SKILL.md) 为准。
