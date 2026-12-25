# 教务系统接口笔记

RUC-Score 用到的登录流程和接口，2026 年 12 月整理，全部来自官网页面自己的请求和公开的前端代码。学校随时可能调整，排查问题时先运行 `ruc-score doctor`，它会逐条验证这里的内容。

代码在 [cas.py](../src/ruc_score/client/cas.py)（登录）、[jw.py](../src/ruc_score/client/jw.py)（查询）、[courses.py](../src/ruc_score/client/courses.py)（选课）和 [campus.py](../src/ruc_score/client/campus.py)（校园网流量）。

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

自助页面 `go.ruc.edu.cn` 只在校园网里打得开，是深澜的产品。它不用登录，看请求来自哪个地址，就知道是哪个账号在上网。

`GET /cgi-bin/rad_user_info?callback=…` 返回 JSONP。用到的字段：

| 字段 | 含义 |
| --- | --- |
| `error` | `ok` 才有下面的内容，否则是这台电脑还没有登录校园网 |
| `remain_bytes` | 页面上的「可用流量」，单位是字节，按 1000 进位。余额里的钱还能买的也算在内，`-999999` 是不限量 |
| `package_remain_bytes` | 页面上的「流量账户」，也就是不用再花钱的那部分 |
| `sum_bytes` | 这个月用了多少 |
| `checkout_date` | 什么时候重新计算，单位是秒，有时是毫秒 |
| `products_name` | 套餐的说明 |

请求不能走代理，否则学校看到的是代理的地址。

## 绩点换算

抄自成绩页面底部的说明：

| 等级 | A | A- | B+ | B | B- | C+ | C | C- | D+ | D | F |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 分数 | 90 | 86 | 83 | 80 | 76 | 73 | 70 | 66 | 63 | 60 | 60 以下 |
| 绩点 | 4.0 | 3.7 | 3.3 | 3.0 | 2.7 | 2.3 | 2.0 | 1.7 | 1.3 | 1.0 | 0 |
