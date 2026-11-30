# 四川大学校园余额 (SCU Balance)

<p align="center">
  <img src="custom_components/scu_balance/brand/icon.png" width="108" alt="SCU Balance Icon">
</p>

[![HACS Custom Repository](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/)

适用于 **Home Assistant** 的四川大学统一身份认证与微服务校园余额集成。纯 Python 异步实现（零外部二进制及第三方编译依赖），兼容所有 HAOS 硬件架构（x86_64 / ARM64），全程支持 UI 图形化配置、HACS 一键安装/更新/卸载，以及**多账号多设备独立查询**。

---

## 核心特性

- **零依赖纯 Python 异步**：内置标准库国密 SM2/SM3 登录加密与 `aiohttp` 隔离 Cookie 会话链（`id.scu.edu.cn` $\rightarrow$ `wfw.scu.edu.cn` $\rightarrow$ `payapp.scu.edu.cn`），会话持久化存储于 HA `.storage`，支持无损自动续期、重启自动恢复，无需手动上传文件或配置 SSH。
- **全图形化 UI 向导**：
  - 登录表单直接内嵌显示统一认证验证码图片，填入提交即可；
  - 登录后自动探测学号已绑定的照明/空调房间供一键确认；若未绑定或需换绑，可在界面通过 **校区 $\rightarrow$ 楼栋 $\rightarrow$ 单元 $\rightarrow$ 房间号** 级联下拉完成绑定；
  - 登录态失效时支持 HA 原生重新认证（Reauth）提醒，填写验证码即可恢复，无需删除重配。
- **原生支持多账号**：
  - 可多次点击「添加集成」分别登录多个学号；每个账号拥有独立的隔离 Cookie 会话与独立的 Home Assistant 设备；
  - 支持按账号分别勾选启用 **校园卡余额**、**宿舍照明电费余额**、**宿舍空调电费余额**（例如同寝室多人只需各加校园卡，或跨寝室多人各自监控全套三项）。
- **容错保态**：单次上游网络抖动（连续失败少于 3 次）自动保留上次有效余额；校园卡与电费互不牵连，仅认证真正过期时触发重新认证提示。

---

## 提供的传感器实体

每个账号会创建一个独立设备（默认命名 `姓名 (学号)` 或自定义别名），按勾选情况提供最多 3 个传感器实体（支持长期统计曲线）：

> **关于电费与电量单位说明**：川大缴费平台接口原生返回电表**剩余电量（`kWh` / 度）**与**实时电价（`元/度`）**。插件默认自动按 **`剩余电量 × 实时电价`** 折算为人民币金额（`元`）展示（并在实体属性 `kwh_remaining` 中保留原生准确度数）；你也可以在添加或「配置」页面中随时切换为直接显示剩余电量（`kWh`）。

| 传感器 | 说明 | 附带属性 (`Attributes`) |
| :--- | :--- | :--- |
| **校园卡余额** | 优先读取微服务电子卡标签，未命中时自动回退至最新电子卡交易流水（单位：`元`） | `net_balance`（网费余额）、`book_borrow_count`（图书借阅量）、`source`（数据来源）、`updated_at` |
| **宿舍照明电费余额** / **剩余电量** | 默认按 `剩余电量 × 电价` 折算余额（`元`），可配置切换为 `kWh` | `kwh_remaining`（原生剩余电量 度）、`price`（实时电价 元/度）、`balance_cny`（折算余额 元）、`room_full`（完整房间名）、`school_name`、`reg_name`、`unit_name`、`room_no`、`updated_at` |
| **宿舍空调电费余额** / **剩余电量** | 默认按 `剩余电量 × 电价` 折算余额（`元`），可配置切换为 `kWh` | `kwh_remaining`、`price`、`balance_cny`、`room_full`、`school_name`、`reg_name`、`unit_name`、`room_no`、`updated_at` |

---

## 通过 HACS 安装（推荐）

> 前提：你的 Home Assistant 已安装 [HACS](https://hacs.xyz/)。

1. 在 Home Assistant 左侧栏打开 **HACS**；
2. 点击右上角 **⋮** 菜单，选择 **自定义存储库 (Custom repositories)**；
3. 在弹出框中填写：
   - **存储库 (Repository)**：`https://github.com/refined-fish/ha-scu-balance`
   - **类别 (Category)**：`集成 (Integration)`
4. 点击 **添加**；
5. 在 HACS 列表中找到 **四川大学校园余额 (SCU Balance)**，点击右下角 **下载 (Download)**；
6. 根据提示 **重新启动 Home Assistant**。

后续有新版本发布时，直接在 HACS 页面即可一键更新；若不再使用，也可在「设备与服务」删除条目并在 HACS 中一键移除。

---

## 添加与配置多账号（UI 操作）

1. 进入 Home Assistant **设置 $\rightarrow$ 设备与服务 $\rightarrow$ 添加集成**；
2. 搜索 **四川大学校园余额**（或 **SCU Balance**）；
3. 填写统一身份认证信息：
   - **学号**、**密码**、页面中显示的 **验证码**；
   - 可选填写 **账户别名**（如“本人”、“室友A”）；
   - 按需勾选需要启用的实体：**校园卡余额**、**宿舍照明电费余额**、**宿舍空调电费余额**；
   - 设置 **轮询间隔**（默认 `360` 分钟即 6 小时，支持 15~1440 分钟；建议保持 $\ge 60$ 分钟以免高频请求）。
4. 若勾选了电费查询：
   - 如果该学号此前已在“川大微服务”绑过房间，向导会自动识别并展示当前房间与余额，直接提交确认即可；
   - 如果尚未绑定或勾选了“重新绑定房间”，界面会依次引导选择 **校区 $\rightarrow$ 楼栋 $\rightarrow$ 单元 $\rightarrow$ 房间号**（空调电费支持一键复用照明房间）。
5. **配置第二个及以上账号**：再次点击 **添加集成 $\rightarrow$ 四川大学校园余额**，输入另一个学号登录即可，每个账号互相完全隔离。
6. **后续修改**：在已添加的账号条目上点击 **配置 (Configure)**，可随时修改别名、轮询间隔、增减启用的实体或更换绑定宿舍房间。

---

## 常见问题

- **提示「重新认证」需要输入验证码怎么办？**
  - 本集成已持久化保存各账号独立的微服务长效会话 Cookie，并支持在子站会话失效时通过微服务 OAuth 自动无损续期（重启 HA 亦会自动恢复）；仅当长效会话与凭证全部彻底失效时，Home Assistant 才会在通知栏提示该账号需要重新认证。点击「重新配置」输入界面上的验证码即可恢复，历史统计数据完全保留。
- **为什么同寝室不用重复查电费？**
  - 当添加第二个同寝室账号时，可以取消勾选「宿舍照明电费余额」和「宿舍空调电费余额」，只保留「校园卡余额」，避免重复实体与多余请求。

---

## 致谢与协议

- 四川大学统一认证及微服务接口协议参考自川大开源项目 [SCU-CLI](https://github.com/The-Brotherhood-of-SCU/SCU-CLI) 与 [Bugaoshan](https://github.com/The-Brotherhood-of-SCU/Bugaoshan)。
- 本项目基于 [MIT License](LICENSE) 开源，仅用于个人学习与校园生活便利，请勿高频恶意请求学校服务器。
