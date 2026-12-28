# swu-checkin-fixed

西南大学**每日查寝打卡**自动脚本（学工平台版）。

> ⚠️ 本项目仅供**学习交流与技术研究**，请勿用于违反校规校纪、法律法规的用途。使用产生的一切后果由使用者自行承担，详见文末 [免责声明](#免责声明)。

---

## 📅 状态变更记录

### 🔴 2026-12-28 · 查寝打卡迁移到学工平台

学校的查寝打卡已从 `of.swu.edu.cn` 迁移到 **学工平台**（`ehallxgdt.swu.edu.cn`）：

- 旧接口 `of.swu.edu.cn/.../cqtj/getTransitionByToday` 现在返回空（`records: []`）
- 新入口：`https://ehallxgdt.swu.edu.cn/xsfwdt/sys/swmcqdkappswu/*default/index.do#/jrqd`
- 新接口：`MobileJrqdController/getKqInfo.do`、`MobileJrqdController/addKqInfo.do`
- 旧 `of.swu.edu.cn` 那套（`check_in.py`）**保留但已不适用**

**新脚本：`xgdt_checkin.py`**

```
账号密码 → uaaap CAS 登录 → 拿 ehallxgdt ticket
  → 有头 Chrome 打开 ticket（自动登录）
  → 打开查寝打卡页
  → 页面内调用 getKqInfo / addKqInfo
```

> **为什么必须用浏览器**：学工平台有瑞数 WAF（412），Python 直接请求会被拦（连 cookie + token 重放都是 400），只有在真实浏览器里（页面上下文 XHR）才能通过。

### ✅ 2026-12-03 · 统一认证登录恢复

之前 12-02 的「未认证授权的服务」是学校侧的临时故障，已恢复。

### 🔴 2026-12-02 · 统一认证失效，曾临时改用 token

学校统一身份认证登录链路故障，曾临时改为「钉钉扫码取 token → 跳过登录打卡」（`SWU_TOKEN`）。
token 实测只有约 2 小时有效；现已不需要。

---

## 使用须知（重要）

1. **请自行检查当天是否打卡成功** —— 建议每天看一眼 GitHub Actions 运行日志（或学校 App 的打卡记录），确认当日出现「打卡成功」。**本项目不对打卡结果负责。**
2. 打卡时段为 **21:00–23:30**（学工平台 `CONFIG_INFO` 里返回）。
3. 学校系统随时可能再次改版导致本项目失效，届时请以学校官方通知为准。
4. 脚本依赖本机/CI 里的 **Chrome/Chromium**，且需要图形环境（Actions 里用 `xvfb-run`）。

## 工作原理

```
[1] uaaap.swu.edu.cn/cas/login?service=ehallxgdt...&federalEnable=true
      → idm.swu.edu.cn 登录页（随机密钥 + 验证码）
      → strEnc 加密账号密码 → POST /am/UI/Login
      → 跟随重定向 → 得到 ehallxgdt 的 ticket
[2] 有头 Chrome 打开 ticket URL → 自动登录学工平台
[3] 打开查寝页：/xsfwdt/sys/swmcqdkappswu/*default/index.do#/jrqd
[4] 页面内 XHR：
      POST .../MobileJrqdController/getKqInfo.do  data={}
        → DD_LIST（打卡地点 + 经纬度 + 允许范围）
        → CONFIG_INFO（打卡时段、IN_TIME）
        → QD_INFO（HAS_QD / 打卡时间 / 地点）
      POST .../MobileJrqdController/addKqInfo.do
        data={"DDDM":"地点代码","QDDZ":"地点","JDZB":"经度","WDZB":"纬度"}
[5] 再次 getKqInfo 确认 HAS_QD=1
```

## 快速开始

### 方式一：GitHub Actions + cron-job.org（推荐）

#### Step 1 · 把仓库推到你的 GitHub

Fork 本仓库，或新建自己的仓库后推送。

#### Step 2 · 配置 Secrets

仓库 → `Settings` → `Secrets and variables` → `Actions` → `New repository secret`：

| 名称 | 值 | 必需 |
|------|-----|------|
| `SWU_USERNAME` | 学号 | ✅ |
| `SWU_PASSWORD` | 密码 | ✅ |

> 不再需要 `SWU_TOKEN`。

#### Step 3 · 生成 Personal Access Token

用于让 cron-job.org 调用 GitHub Actions API（Fine-grained token，仅本仓库，权限 `Actions: Read and write`）。

#### Step 4 · 创建 cron-job.org 任务

| 配置项 | 值 |
|---|---|
| **URL** | `https://api.github.com/repos/你的用户名/swu-checkin-fixed/actions/workflows/checkin.yml/dispatches` |
| **请求方法** | `POST` |
| **标头** | `Authorization: Bearer 你的PAT`<br>`Accept: application/vnd.github+json`<br>`Content-Type: application/json` |
| **请求本体** | `{"ref":"main"}` |
| **时区** | `Asia/Shanghai` |

**频率建议：每天 21:05、22:05、23:05 各触发一次（北京时间）**

#### Step 5 · 验证

在 GitHub Actions 页面看运行日志：

```
开始执行学工平台查寝打卡...
返回码: 2
今日已打卡（2026-12-28 22:46:29，地点已隐藏）
```

> **关于 cron-job.org 的「测试运行」按钮**：GitHub 的 `dispatches` 接口返回 **204 No Content（空响应体）**，cron-job.org 的测试运行读不到内容，可能提示「无法验证您的测试运行请求」。**不影响实际触发**——看 Actions 里有新运行记录即可。

### 方式二：本地运行

#### 环境要求

- Python 3.8+（依赖：`requests`、`ddddocr`、`websocket-client`）
- **Chrome / Chromium**（脚本会启动有头 Chrome）
- Windows 上直接跑；Linux 无显示器时用 `xvfb-run -a python xgdt_checkin.py`

#### 安装依赖

```bash
python -m venv .venv
```

```bash
.venv\Scripts\activate
```

```bash
pip install -r requirements.txt
```

#### 设置环境变量

```powershell
$env:SWU_USERNAME = "你的学号"
$env:SWU_PASSWORD = "你的密码"
```

```bash
export SWU_USERNAME="你的学号"
export SWU_PASSWORD="你的密码"
```

#### 运行

```bash
python xgdt_checkin.py
```

Windows 也可以双击 `run_checkin.bat`（读环境变量）。

#### 只检查登录是否正常

```bash
python -c "from verify import verify; print(verify('学号', '密码'))"
```

### 方式三：旧版（已不适用，仅参考）

`check_in.py` 调用的是 `of.swu.edu.cn` 的旧查寝接口（`cqtj/getTransitionByToday`），
**2026-12-28 起不再返回任务**，仅保留作参考。
`get_token_from_browser.py` / `get_token.bat` / `check_login_status.py` 同样属于旧流程。

## 返回码（xgdt_checkin.py）

| 代码 | 含义 |
|------|------|
| `0` | 当前不在打卡时间段（21:00–23:30）|
| `1` | 打卡成功 |
| `2` | 今日已打卡 |
| `3` | 登录失败（账号密码/验证码）|
| `4` | 网络或浏览器错误 |
| `6` | 会话失效（打开学工平台超时）|

`check_in.py`（旧）返回码：0 无任务 / 1 成功 / 2 已签到 / 3 账号错误 / 4 网络错误 / 5 请假 / 6 token 失效。

## 常见问题

**Q：为什么今天返回「当前不在打卡时间段」？**
学校打卡时段是 21:00–23:30，没到点或已过点。

**Q：日志显示「今日已打卡」**
正常（返回码 2），不用再打。

**Q：本地遇到空白页 / 打不开学工平台**
学工平台有 WAF，**无头 Chrome 会被拦成空白页**，必须用有头模式；Linux 下用 `xvfb-run`。

**Q：找不到 Chrome**
装 Chrome/Chromium，或设置 `CHROME_PATH` 环境变量指向可执行文件。

**Q：账号密码登录失败**
确认密码正确；脚本用 ddddocr 识别 idm 验证码，重跑一次通常能过。

**Q：GitHub Actions 上 Chrome 能用吗？**
可以。workflow 里已装 `xvfb`，用 `xvfb-run -a python xgdt_checkin.py` 启动 Chrome（runner 自带 Chrome）。

**Q：打卡地点/经纬度从哪来？**
来自 `getKqInfo.do` 返回的 `DD_LIST`（学校记录的你的住宿地点、经纬度与允许范围），脚本直接取第一个地点提交。

**Q：想改时间？**
改 cron-job.org 的触发时间即可。

## 文件说明

```
├── xgdt_checkin.py             # 【新】学工平台查寝打卡主程序
├── capture_xgdt.py             # 抓包工具：打开学工平台记录接口（调试用）
├── check_in.py                 # 【旧】of.swu.edu.cn 查寝打卡（已不适用）
├── get_info.py                 # CAS 登录链（uaaap→idm）+ 信息查询（新脚本复用）
├── verify.py                   # 仅验证账号密码
├── des.py                      # 3DES 加密实现（strEnc）
├── get_token_from_browser.py   # 【旧】扫码取 token
├── check_login_status.py       # 【旧】检测 of.swu 登录是否恢复
├── get_token.bat / run_checkin.bat
├── requirements.txt
└── .github/workflows/
    └── checkin.yml             # GitHub Actions（xvfb + Chrome + xgdt_checkin.py）
```

## 📌 Fork / 复用时必须修改的地方

| 位置 | 改成什么 |
|---|---|
| cron-job.org 任务里的 URL | `https://api.github.com/repos/你的用户名/swu-checkin-fixed/...` |
| GitHub Secrets | `SWU_USERNAME` / `SWU_PASSWORD` |
| 命令行里的 `-R` 参数 | `你的用户名/swu-checkin-fixed` |
| `run_checkin.bat` | 里面的 **Python 路径** |

> 本文档示例里出现的 `rebornnight` 是作者账号，**复用时请换成你自己的 GitHub 用户名**。

## 项目来源

签到逻辑源自 [Sorynthia/swu-checkin](https://github.com/Sorynthia/swu-checkin)，由 [@rebornnight](https://github.com/rebornnight) 维护修复。

## 免责声明

1. 本项目仅供**学习交流与技术研究**使用，请勿用于任何违反校规校纪、法律法规的用途。
2. 使用者应自行了解并遵守西南大学及当地关于考勤、签到的相关规定；使用本项目产生的一切后果（包括但不限于学校处分、账号封禁、数据泄露等）**由使用者自行承担**。
3. 本项目涉及自动登录与打卡操作，请合理使用，不建议代替本人真实出勤行为。
4. 作者不对因使用本项目而造成的任何直接或间接损失负责，亦不对第三方修改、二次分发后的版本负责。
5. 作者**不负责本项目的后续维护与使用支持**；本项目按「现状」提供，如因学校系统升级、接口变更等导致失效，请使用者自行处理。
6. 打卡结果以学校系统记录为准；请自行确认每日是否打卡成功，作者不对打卡结果负责。
7. 使用本项目即视为同意以上条款；不同意请勿使用。
