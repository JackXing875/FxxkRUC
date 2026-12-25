# 教务系统接口笔记

RUC-Score 用到的登录流程和接口，2026 年 12 月整理，全部来自官网页面自己的请求和公开的前端代码。学校随时可能调整，排查问题时先运行 `ruc-score doctor`，它会逐条验证这里的内容。

代码在 [cas.py](../src/ruc_score/client/cas.py)（登录）、[jw.py](../src/ruc_score/client/jw.py)（查询）、[courses.py](../src/ruc_score/client/courses.py)（选课）和 [campus.py](../src/ruc_score/client/campus.py)（校园网认证和流量）。

## 登录

旧入口 `v.ruc.edu.cn` 已经停用。新的登录经过统一身份认证 `cas.ruc.edu.cn`，它是 Apereo CAS：

1. `GET https://jw.ruc.edu.cn/secService/oauthlogin`，跳转到 `cas.ruc.edu.cn/cas/oauth2.0/authorize`。
2. 没有登录过就停在 `/cas/login`；已经登录就直接跳回教务系统。
3. 回到教务系统后，Cookie `token` 里是一个 JWT，之后的请求都带着它。前端把它移到了 `localStorage.qzdatasoft`。

所以只要 `cas.ruc.edu.cn` 的 Cookie 还有效，重新走一遍第 1 步就能拿到新 token，不需要再登录。

教务系统的 token 和这个 Cookie 各有各的有效期。程序开着时会不断换新 token，用不到 Cookie；电脑睡眠久了 token 失效，才靠 Cookie 恢复。

### 微信

登录页的源码里有一个 `loginLT`，它代表这一次登录。

| 请求 | 说明 |
| --- | --- |
| `GET /cas/generateQRCode?loginLT=…` | 二维码图片，有效期 180 秒。重新请求就重新计时，已经过期的也会重新有效 |
| `POST /cas/analogLogin` | 每 2 秒查一次，返回的内容见下表 |

| `analogLogin` 返回 | 含义 |
| --- | --- |
| 空内容 | 还在等 |
| `success`、`refresh` | 重新打开登录页就能完成登录 |
| `expired` | 二维码过期了，重新请求一次图片就行 |
| `userlimit` | 这个微信号不能登录 |
| HTTP 401 | 学校已经不记得这个登录页了，要从头开始 |

官网的页面每隔 175 秒重新请求一次图片，所以一直开着也不会过期。程序也这样做，推送出去的登录链接因此几小时内都能点。

二维码的内容是一个普通链接，在微信里点开和扫码是一样的：

```
https://cas.ruc.edu.cn/cas/weChatServiceCASLogin?service=<编码后的确认页地址>
```

确认页地址是 `https://cas.ruc.edu.cn/cas/_mobile/scanlogin/sudy_renda/confirm.jsp?loginLT=…`。

`analogLogin` 必须带 `Content-Length: 0`，否则返回 502。

### 密码

提交到登录页自己的地址，字段有 `username`、`password`、`authcode`（验证码，图片在 `/cas/captcha.jpg`）、`rememberMe=true`（7 天内自动登录）、`execution`（登录页源码里的一次性参数）、`encrypted=true`、`_eventId=submit`、`loginType=1`。

登录页的脚本里有 RSA 加密的代码，但页面没有加载它依赖的 `security.js`，浏览器实际提交的是明文，由 HTTPS 保护。程序跟随页面的实际行为：页面哪天加载了，就改为加密。

## 查询

教务系统是强智的产品。所有请求都带这些请求头。其中 `Referer` 不能少，否则下载接口表会返回 403：

```
TOKEN: <JWT>
X-Requested-With: XMLHttpRequest
app: PCWEB
locale: zh_CN
userRoleCode: <角色代码，有多重身份时必须带上学生的那个>
Referer: https://jw.ruc.edu.cn/Njw2017/index.html
```

返回的格式都是 `{"errorCode": "success", "errorMessage": "", "data": …}`。

| 用途 | 请求 |
| --- | --- |
| 检查 token | `GET /secService/assert.json` |
| 换新 token | `POST /secService/kaptcha/renew`，官网页面开着时就靠它保持登录 |
| 接口表 | `GET /resService/data/api.json`，约 5 MB，全站两万多个接口的代号和地址 |

其余接口都是 `POST /resService` 加上下面的地址，并带上 `resourceCode` 和 `apiCode` 两个参数。代号写在 [jw.py](../src/ruc_score/client/jw.py) 开头。地址返回 404 时，程序会去接口表里按代号找新地址。

| 用途 | 地址 |
| --- | --- |
| 成绩 | `/jwxtpt/v1/xsd/cjgl_xsxdsq/findKccjList` |
| 研究生成绩 | `/jwxtpt/v1/xsd/cjgl_xsxdsq/findYjsKccjList` |
| 是否完成评教 | `/jwxtpt/v1/xsd/cjgl_xsxdsq/pjxtCheck` |
| 分项成绩的名称 | `/jwxtpt/v1/cjgl/cjglInfo_cjglCjkzInfo/findCjxmInfo` |
| 专业排名 | `/jwxtpt/v1/xsd/cjgl_xsxdsq/professionalRankingQuery` |
| 个人信息 | `/jwxtpt/v1/jczy/userIndex/findUserDetailNew` |

### 成绩

先查 `pjxtCheck`。`sfckcjcode` 不是 `1` 说明还有课没评教，这时要把返回的 `kthList` 原样放进成绩查询的请求里：

```json
{
  "pyfa007id": "1",
  "jczy013id": [],
  "fxjczy005id": "",
  "cjckflag": "xsdcjck",
  "page": { "pageIndex": 1, "pageSize": 500, "orderBy": "…", "conditions": "QZDATASOFT…" }
}
```

`pyfa007id` 是培养方案，`1` 是主修。`conditions` 是筛选条件的 JSON，编码方式见 [crypto.py](../src/ruc_score/client/crypto.py) 的 `encode_conditions`。

返回的列表里有两种行。有 `kcname` 的是课程：

| 字段 | 含义 |
| --- | --- |
| `kcname`、`jsname`、`kclbname` | 课程、教师、类别 |
| `xf` | 学分 |
| `zcjname1` | 最终成绩，可能是分数，也可能是 `P` 这样的文字 |
| `jd` | 页面上叫「学分绩点」。它可能是绩点，也可能乘过学分，程序拿百分制成绩核对后决定 |
| `cjxm1`、`cjxm2`、`cjxm3`… | 分项成绩，名称要另外查 |
| `cjbzname` | 成绩标志，如重修、缓考 |
| `cjgl016id` | 记录编号 |
| `cjgl037id` | 考试状态：`2` 是免修；`4`、`5`、`6` 是缺考、违纪等，页面显示 0 分 |

没有 `kcname` 的是学期汇总：`xnxq` 学期、`zxf` 总学分、`sumxf` 参与计算的学分、`sumxfjd` 学分绩点之和、`pjxfjd` 学期平均学分绩点。总绩点等于各学期 `sumxfjd` 之和除以 `sumxf` 之和。

### 错误码

选课的错误码另外列在[后面](#提交)。

| 代码 | 含义 | 程序的处理 |
| --- | --- | --- |
| `security.httpstatu.401.1006` | 登录已过期 | 用统一身份认证的 Cookie 重新换取 token |
| `security.httpstatu.401.1004` | 账号已在别处登录 | 暂停半小时 |
| `security.httpstatu.401.3021` | 在线终端数过多 | 暂停半小时 |
| `HTTP_STATUS.429` | 请求太频繁 | 拉长间隔 |

## 课表

对应[学生课表页](https://jw.ruc.edu.cn/Njw2017/index.html#/student/student-course-list/)。按公开前端脚本整理，接口字段由模拟响应覆盖，尚未用真实学生账号核对。以下均通过已有登录会话请求，资源号除公共字典外是 `XSMH0701`。

| 顺序 | 接口 | 请求与响应 |
| --- | --- | --- |
| 学期 | `/jwxtpt/v1/jczy/jwPublic_dic/findPublicDic` | 传 `{"JwPublicXnxq": {}}`。取同名数组，`sfdqxqcode=1` 表示当前学期 |
| 节次 | `/jwxtpt/v1/xsd/xsdjsjygl_info/searchPkgl002List` | 传 `jczy013id` 和 `dwcheck: "1"`。取匹配学期的最后一套时间模式，只有 `sfxscxdycode=1` 才继续。节次看 `pkgl00201List[].zyxjs` |
| 本人课表 | `/jwxtpt/v1/xsd/xsdqxxkb_info/searchOneXskbList` | 传 `jczy013id` 和上一步的 `pkgl002id`，省略周次，读取整个学期 |
| 校历 | `/jwxtpt/v1/jczy/educationInfo_jxzlInfo/findWeekCalendarList` | 传 `xnxq`（学期 ID）。`jxzllist` 里的 `rq` 是日期，`zc` 是周次，`remark` 和 `zlbzlb_name` 是校历说明 |

`pksj` 的第一位是星期，后面每两位是一节，例 `10102` 表示周一第 1、2 节。时间优先取课上的 `idjkssj`、`idjjssj`，否则按节次补齐。周次先看 `pkzcmx`，再看 `pkzc` 和 `sjbz_name` 的单双周标记。`sftkcode=1` 是停开，`pkztcode=8` 是会议占位。校历缺失时不推算今天是第几周。

面板的 `GET /api/timetable?semester=…` 只读缓存。向 `POST /api/timetable` 提交可选的 `semester` 获取新课表，省略时用当前学期。自动更新遇到账号在别处登录时会让开，只有手动刷新传 `insist: true`。

### 作业

作业由本人录入。面板在 `GET /api/state` 的 `homework.items` 里返回本人的作业，`due` 是 Unix 秒数，`ahead` 是还要提前多少秒提醒。以下写操作需要面板的访问权限和 `X-RUC-Score: 1` 请求头。

| 请求 | JSON 内容 |
| --- | --- |
| `POST /api/homework` | `course`、可选的 `what`、`due`（北京时间，格式 `YYYY-MM-DDTHH:MM`），截止时间在未来 366 天内 |
| `PUT /api/homework` | `id` 和要改的字段，支持上面三项和布尔值 `done` |
| `DELETE /api/homework` | `id` |

提醒线程在面板启动时运行，不受查分时段限制。提前 86400 秒和 3600 秒触发，过期或已完成的作业不发送。失败的渠道单独重试，到了下一次提醒时间，只发送最新一次。

## 选课

来自 `/Njw2017/student/student-choice-center/` 下面的页面。按官网的先后顺序是：

| 步骤 | 接口 | 说明 |
| --- | --- | --- |
| 有哪几轮 | `/jwxtpt/v1/xsd/stuCourseCenterController/findXsxkjdList` | 列表在 `resRmd.items`。`isShow` 是 `1` 的可以进入；`xkkssj`、`xkjssj` 是起止时间，`mtkssj`、`mtjssj` 是每天的起止时间 |
| 进入一轮 | `/jwxtpt/v1/xsd/stuCourseCenterController/findZxxkByEntry` | 必须先调用它，后面的才认。`xkkzMap` 是这一轮的规则，`showXklbList` 是有哪几种选课，`16` 是常规选课 |
| 有哪几类课 | `/jwxtpt/v1/xsd/stuCourseCenterController/findXsxkjdByOne` | 在 `xfyqMap` 或 `xfyqNoXnxq` 的 `xkgl011011List` 里。`ms` 或 `sfxkcode` 是 `0` 的不显示 |
| 一类课的教学班 | `/jwxtpt/v1/xsd/stuCourseCenterController/findKcInfoByflByRmdx` | `pageSize` 是 0 时返回全部。带上 `isFresh: "1"` 就是「刷新已选人数」 |
| 要一起选的班 | `/jwxtpt/v1/xsd/stuCourseCenterController/findLlsjXkByRmdx` | 理论课带实验课、大班课带小班课 |
| 学校的提示 | `/jwxtpt/v1/xsd/stuCourseCenterController/findZxKcByXxkc` | `returnMsg` 有内容时，官网会弹出来问要不要接着选 |
| 课表 | `/jwxtpt/v1/xsd/stuCourseCenterController/getUserKb` | 用来判断时间冲突，判断是在页面上做的 |
| 提交 | `/jwxtpt/v1/xsd/stuCourseCenterController/saveStuXkByRmdx` | 内容见 `CourseCenter.order` |
| 选课结果 | `/jwxtpt/v1/xsd/stuCourseCenterController/findXkResList` | 已经选上的在 `kcCahe` 里（学校就是这么拼的） |

`xkkzMap` 里用到的规则：

| 字段 | 含义 |
| --- | --- |
| `xkcscode12` | `0` 是有名额就直接选上；否则是报志愿，结束后统一筛选 |
| `xkcscode10` | `3` 是只能退课 |
| `xkcscode23` | `0` 是要检查时间冲突 |

教学班里用到的字段：

| 字段 | 含义 |
| --- | --- |
| `id`、`jczy010id` | 教学班和课程的编号 |
| `kcmc_name`、`ktmc_name`、`kth`、`skls_name` | 课程名、班名、班号、教师 |
| `xxrs`、`xkrs` | 容量、已选人数，相减就是名额 |
| `isyxqtkc`、`ctkc` | 这门课是不是已经选过、时间是不是冲突 |
| `llsjbdh`、`cfbs` | 有内容就表示要和别的班一起选 |
| `kbinfo` | 上课时间。每次课用 `~` 隔开，一次课里的各项用 `@` 隔开：周次、周次明细、星期和节次（`20304` 是星期二 3-4 节）、没有用到的一项、教室、开始时间、结束时间 |

### 提交

`errorCode` 是 `success` 就是选上了。没有等到回复时不能重发，要去选课结果里看。常见的错误码：

| 代码 | 含义 | 程序的处理 |
| --- | --- | --- |
| `eywxt.save.xkrsDyPkrs.error`、`eywxt.save.stuLimit.error` | 人满了 | 接着等 |
| `eywxt.query.xkCacheCreate.error`、`eywxt.save.xkCache.error` | 选课数据还在准备 | 过几秒再试 |
| `eywxt.save.kbCt.error` | 时间冲突 | 停下来通知本人 |
| `eywxt.save.msLimit.error` | 门数超过要求 | 停下来通知本人 |
| `eywxt.query.stuExists.error` | 已经选过 | 去选课结果里核对 |

错误码有几十种，完整的含义在 [jw.py](../src/ruc_score/client/jw.py) 的 `_MESSAGES` 里。没见过的按学校返回的文字判断，还是认不出来的，试 3 次就停。

## 校园网流量

[登录页](https://go.ruc.edu.cn/srun_portal_pc?ac_id=1&theme=ruc)和[成功页](https://go.ruc.edu.cn/srun_portal_success?ac_id=1&theme=ruc)使用深澜 SRun。在同一条已认证连接上实测，两页的 `CONFIG.online` 分别为 false 和 true。是否在线要查自助接口。

`GET /cgi-bin/rad_user_info?callback=…` 返回 JSONP。用到的字段：

| 字段 | 含义 |
| --- | --- |
| `error` | `ok` 才读取流量。只有 `not_online_error` 触发重连判断，网络异常或其他错误不代表未认证 |
| `user_name` | 自动登录后核对是不是本人，只在本机比较 |
| `remain_bytes` | 页面上的「可用流量」，单位是字节，按 1000 进位。余额里的钱还能买的也算在内，`-999999` 是不限量 |
| `package_remain_bytes` | 页面上的「流量账户」，也就是不用再花钱的那部分 |
| `sum_bytes` | 这个月用了多少 |
| `checkout_date` | 什么时候重新计算，单位是秒，有时是毫秒 |
| `products_name` | 套餐的说明 |

### 本机重连

学校的 [main.js](https://go.ruc.edu.cn/static/themes/ruc/js/main.js) 在启动时读取「保持登录状态」保存的信息，走账号登录流程。[Portal.js](https://go.ruc.edu.cn/static/themes/ruc/js/Portal.js) 负责请求挑战、提交和跳转。程序采用同样的账号认证请求格式，凭据由本机加密存储管理，不读取或写入浏览器的记住密码 Cookie。

1. 从登录页读取当前连接的地址，核对本机网卡。所有请求使用固定 HTTPS 来源，不使用系统代理，不跟随重定向。
2. 调用 `get_challenge`，核对返回的客户端地址和一次性挑战。提交前再次确认仍然离线。
3. 先记录此次尝试，再向 `srun_portal` 提交一次。用新的无 Cookie 会话查询 `rad_user_info`，匹配账号并成功解析流量才算恢复。遇到其他账号不发下线请求。

在线查询、登录页地址和挑战响应已在校园网上做只读核验。使用虚构账号和模拟响应在离线浏览器中运行校方脚本，核对两组提交参数。拒绝、超时和登录后状态变化通过[本地模拟门户测试](../tests/test_campus_auth.py)覆盖，未使用真实密码进行断线重连测试。

## 绩点换算

抄自成绩页面底部的说明：

| 等级 | A | A- | B+ | B | B- | C+ | C | C- | D+ | D | F |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 分数 | 90 | 86 | 83 | 80 | 76 | 73 | 70 | 66 | 63 | 60 | 60 以下 |
| 绩点 | 4.0 | 3.7 | 3.3 | 3.0 | 2.7 | 2.3 | 2.0 | 1.7 | 1.3 | 1.0 | 0 |
