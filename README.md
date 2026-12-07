# 盲文并击键盘确认（Braille Chord Check）

盲文课开课前，老师用本网页确认教室键盘上哪些键可以用于六点并击：

- 为盲文六个点（点 1–6）各填写一个**原键**和一个**备用键**，共 12 个键，
  必须是 **12 个互不相同的字母键（a–z）**；
- 填写本课会用到的**点组**（每个点组是若干个点的集合，如 `12` = 点 1+点 2）；
- 网页按“换键从少到多、证据从缺到全”的策略提示**本轮该按哪些键**；
- 老师点「开始试按」→ 按提示把指定键**同时并击**（至少出现过全部键同按）→ 松手 → 点「结束本轮」；
- 判定：**指定键曾全部同时按住，且整轮没有收到任何多余键**才通过；
  **窗口失焦 / 页面隐藏立即作废本轮**；
- 同一组**实体键**（按 `KeyboardEvent.code` 物理键位识别）只认最近一次有效试按，
  不同摆法只要某个点组对应的实体键集合相同就**共用该结果**；
- 当存在一套摆法满足「本课所需点组全部通过」且「换键更少的每一种摆法都至少有一组失败」时，
  给出**推荐摆法**；证据不足时提示下一组要试的键；64 种摆法（2⁶）全部被排除则报**无解**；
- 老师可随时对任意点组/摆法**复测**，推荐与引导会随最新结果立即更新
  （复测把通过改成失败时，原推荐立即撤回）。
- **双机「请松开」协作（本轮新增）**：学生点「开始试按」后可把**本轮指导页**生成链接发给老师
  （`/t/<房间号>`，老师在另一台电脑/另一个浏览器打开）。老师页实时显示学生当前按住的实体键
  （每次按下有一次性 `pressId`，松手重按即新实例）；老师点一枚按住的键即发一条「请松开」，
  **同一房间一条提示处理完（已照做/已错过/已收起）才能发下一条**。学生页收到提示时核对老师点的
  那次按键实例是否仍按住：仍按住才亮大字提示，随后收到**这一次**松键才回报「已照做」；若已松手
  （哪怕同键又按下）则不显示、直接回报「已错过」。试按结束或失焦作废时，未完成提示统一收起；
  下一轮点「开始试按」后重新发送，会生成**新房间/新指导页链接**，旧房间冻结留痕。

技术栈：**Python 3 标准库**（`http.server`，无第三方依赖）+ 原生 HTML/CSS/JS + **Docker Compose**。

## 目录

```
server.py              # 标准库 HTTP 服务：配置校验、轮次判定、64 摆法分析/推荐引擎、双机房间与提示 API
web/index.html         # 学生单页结构（配置/试按/推荐/矩阵/记录 + 共享面板 + 松开提示横幅）
web/app.js             # 学生端：配置表单、物理键盘采集、轮次状态机、共享房间轮询/提示判定、渲染
web/teacher.html       # 老师端页面（指导页 + 实时按住键 + 请松开状态）
web/teacher.js         # 老师端：房间轮询、按键实例渲染、点键发提示、状态展示
web/styles.css         # 学生端样式（大字/高对比/键帽/矩阵/共享面板/提示横幅）
web/teacher.css        # 老师端样式（可点键帽、提示状态色）
Dockerfile             # python:3.12-slim，仅拷贝源码，非 root 运行，带 healthcheck
docker-compose.yml     # 启动服务，映射 8000 端口
tests/test_server.py   # 标准库 unittest：规则引擎 + 推荐状态机 + HTTP 冒烟（17 项）
tests/test_collab.py   # 标准库 unittest：房间/按键实例/串行提示/状态机/收起/HTTP（10 项）
tests/e2e_check.cjs    # Playwright 真实浏览器 E2E：原单页 36 项断言（需自行安装 playwright）
tests/e2e_collab.cjs   # Playwright 双浏览器 E2E：学生+老师两进程，协作链路 35 项断言
```

## 用 Docker Compose 启动（推荐）

```bash
cd /workspace
docker compose up --build
# 浏览器打开 http://localhost:8000
```

若宿主机 8000 端口被占用，把 `docker-compose.yml` 里的 `"8000:8000"` 改成 `"8010:8000"`，
然后访问 `http://localhost:8010`。

容器内服务监听 `0.0.0.0:8000`，健康检查访问 `/api/health`。

## 双机演示：学生页 + 老师页（两个浏览器）

1. 按上面启动服务（Docker Compose 或 `python3 server.py`）。
2. **学生电脑/浏览器 A** 打开 `http://localhost:8000`（另一台电脑则用
   `http://<学生机局域网IP>:8000`；学生页共享框会自动列出探测到的局域网地址），
   完成第 1 步配置后点「保存配置并开始」，在第 2 步点「开始试按」。
3. 点试按区下方的 **「把本轮指导页发给老师」**，生成形如
   `http://localhost:8000/t/369f078c` 的老师端链接（可复制、可直接新开标签页）。
4. **老师电脑/浏览器 B** 打开该链接（同一台机器演示时再开一个浏览器/无痕窗口即可；
   页面也支持在落地页粘贴链接或 8 位房间号进入）。老师页上方显示本轮指导页
   （点组、盲文图、应按键帽、摆法编号），下方实时显示学生正按住的实体键键帽
   （带本次按键实例号）。
5. 学生按下指导键（如默认点组 1 的 `F`），老师页出现红色可点键帽
   **「请松开 F」**；老师点它 → 学生页顶部弹出红色大字横幅
   **「老师请你松开这枚键 / F」**。学生松开**这一次**按键后：
   - 学生横幅消失，老师页该条提示变绿 **「✓ 已照做」**；
   - 提示未结束前，老师页所有发送按钮禁用（服务端也会对第二条返回 409）。
6. **错过场景**：老师点键后、学生页收到提示前，学生先松手再按下同一个键
   （产生新的 `pressId`）。旧提示到达时学生页不亮横幅，老师端该条显示
   红色 **「✕ 已错过」**，且记录的是老师当时点击的旧按键实例。
7. 点「结束本轮」或窗口失焦/页面隐藏导致作废时，仍未完成的提示在老师端变灰
   **「已收起」**，学生横幅同步收起。下一轮重新「开始试按」后再点发送，
   会得到**新的房间号与新链接**；老师打开新链接即看到新一轮指导页，旧房间保持已结束。

> 实现要点：房间与提示状态全部在 `server.py` 的内存 `RoomManager` 中（线程安全），
> 学生端每 200ms 独立上报按住实例、每 ~220ms 轮询房间；老师端每 250ms 轮询。
> 提示状态机：`sent → shown → complied`，或 `sent → missed`，
> 任意开放态 `sent/shown → dismissed`（round-end）。

## 不用 Docker，直接运行

需要 Python 3.10+（开发与实测使用 Python 3.11；容器使用 3.12），无需安装任何包：

```bash
cd /workspace
python3 server.py                 # 监听 0.0.0.0:8000
HOST=127.0.0.1 PORT=8011 python3 server.py
```

打开 `http://localhost:8000`。

## 老师操作流程

1. 第 1 步核对/修改六个点的原键、备用键（页面已预填一套常见映射：
   原键 `f d s j k l`，备用键 `r e w u i o`，12 键互异），
   并用点号勾选本课点组（已预填 `1`、`12`、`123` 三个示例）。
2. 点「保存配置并开始」。保存配置会清空旧试按证据（键位/点组变了，旧实体键证据不再对应）。
3. 第 2 步按页面大键帽提示操作：开始 → 并击 → 松开 → 结束。
   采集区实时显示当前按住的物理键、是否已全键同按、是否出现多余键。
   开始后可点「把本轮指导页发给老师」生成 `/t/<房间号>` 链接，让老师在另一台电脑
   看实时按键并发「请松开」；完整双机节奏见上文「双机演示」。
4. 第 3 步查看推荐：绿色卡片给出推荐摆法（每个点用原键还是备用键、换键数、
   每组证据与「复测此组」按钮）；琥珀色表示证据不足并给出下一组键；
   红色表示 64 种摆法全部排除（无解，需换键或改点组后重新配置）。
5. 任何时候都可在「全部 64 种摆法与点组证据」矩阵中点状态格，
   把任意「摆法 × 点组」设为本轮目标进行复测；也可用「清空试按记录」重新取证。

## 判定与推荐规则（实现口径）

- 一轮的时间窗为点击「开始试按」到点击「结束本轮」；浏览器记录每个
  `keydown/keyup` 的 `code` 与相对时间戳，提交给服务端复算，前端只负责采集与实时提示。
- 判定：
  - `blurred=true`（窗口 `blur` 或 `visibilitychange=hidden`）→ `void`，
    记录留痕但**不进入证据**；
  - 否则重放事件流维护按下集合：目标 `code` 集合曾被按下集合包含 → `chordEver`；
    任何不在目标集合内的 `keydown`（含 Shift/Ctrl 等修饰键）→ 多余键；
  - `chordEver && 无多余键` → `pass`，否则 `fail`（原因 `missing-chord` / `extra-keys`）。
- 证据索引键为目标字母排序后的规范键集（如 `{d,f}` → `"df"`），
  每个键集只保留**最近一次非作废轮**的判定；复测结果覆盖旧结果。
- 摆法 = 6 个点各自二选一（原键/备用键），共 64 种，`swaps` = 使用备用键的点数。
  某摆法对某点组所需的物理键集在证据中的状态为 `pass/fail/无`；
  任一百分点组 `fail` → 摆法 `excluded`；全部 `pass` → `passing`；否则 `unknown`。
- 推荐集合：所有 `passing` 摆法中，满足「换键数严格更少的每个摆法都 `excluded`」者；
  取其中换键数最少、编号最小者作为主推荐（同换键数的其他合格摆法在卡片中提示）。
- 无推荐时的引导：取换键数最少的非 `excluded` 摆法，选其第一个尚无证据的点组作为下一轮目标；
  若所有摆法均 `excluded` → `no-solution`。

## HTTP API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/health` | 健康检查 |
| GET | `/api/state` | 配置 + 分析结果（64 摆法、推荐、引导）+ 最近 30 条记录 |
| PUT | `/api/config` | 保存 `{dots:[{primary,backup}×6], groups:[[点号索引…]]}`；校验 12 键互异字母、点组合法非空不重复；保存后清空证据 |
| POST | `/api/trials` | 提交一轮 `{groupIndex,bits,events:[{t,type,code}],blurred}`，服务端复算并返回新快照（含 `trial`） |
| POST | `/api/clear-evidence` | 保留配置、清空全部试按证据 |
| POST | `/api/rooms` | 学生创建协作房间，body `{target:{本轮指导页快照}}`；返回 `{roomId,teacherPath:"/t/<id>",room}` |
| GET | `/api/rooms/<id>?role=student\|teacher` | 轮询房间快照：指导页、`presence.held:[{code,pressId}]`、`nudges`、`openNudge`、在线时间、`canSend`；`role` 用于刷新对应端在线时间 |
| POST | `/api/rooms/<id>/presence` | 学生上报当前按住实例 `{held:[{code,pressId}],roundActive}`（每 200ms 及按键变化时） |
| POST | `/api/rooms/<id>/nudges` | 老师发提示 `{code,pressId}`；房间已结束或存在未完成提示时返回 **409**；成功返回 `{nudge,room}`，nudge 初始 `status:"sent"` |
| POST | `/api/rooms/<id>/nudges/<nid>/report` | 学生回报 `{status:"shown"\|"missed"\|"complied"}`；非法/迟到跃迁幂等忽略，返回 `{nudge,room}` |
| POST | `/api/rooms/<id>/round-end` | 学生通知本轮结束 `{reason:"ended"\|"void"}`；房间置 `roundActive:false` 并把所有 `sent/shown` 提示置 `dismissed` |
| GET | `/api/net-info` | 返回 `{lanIps:[...] ,port}`，供学生页展示另一台电脑的局域网地址 |
| GET | `/teacher.html?room=<id>` 或 `/t/<id>` | 老师端页面（`/teacher` 与 `/t/<id>` 为友好路由，均返回 `web/teacher.html`） |

## 本次交付：双机「请松开」协作 —— 改了什么

**后端 `server.py`（纯标准库，无新依赖）**
- 新增 `RoomManager` / `ShareRoom` / `RoomAPIError`：内存房间表（线程锁、24h TTL、
  最多 200 间），房间保存本轮指导页快照、学生按住实例 `presence.held=[{code,pressId}]`、
  nudge 列表与串行槽位。
- 新增 API：`POST /api/rooms`、`GET /api/rooms/<id>`、
  `POST /api/rooms/<id>/presence`、`POST /api/rooms/<id>/nudges`（开放提示存在时 409）、
  `POST /api/rooms/<id>/nudges/<nid>/report`（状态机 + 幂等）、
  `POST /api/rooms/<id>/round-end`（收起全部未完成提示）、`GET /api/net-info`；
  新增友好路由 `/teacher` 与 `/t/<id>` 返回老师页。
- 提示状态机：`sent → shown → complied`；`sent → missed`；
  `sent/shown → dismissed`（轮次结束/作废）。非法/迟到回报幂等忽略，不复活已结束房间。
- 原有配置校验、轮次判定、64 摆法分析/推荐、旧 API 行为完全不变。

**学生端 `web/index.html` / `web/app.js` / `web/styles.css`**
- 第 2 步新增「双机协作」面板：开始试按后可创建房间，展示本机链接、自动探测的
  局域网地址、复制/打开按钮、老师连接状态、本房间提示记录。
- 每枚物理键的每次非重复按下生成唯一 `pressId`（`p<轮次id>-<序号>`），
  维护 `code → 当前 pressId`；新增独立的 200ms 按键上报循环与 ~220ms 房间轮询循环。
- 收到 `sent` 提示时以 `activeByCode.get(code) === nudge.pressId` 做**实例级核对**：
  匹配才显示红色大字横幅并回报 `shown`；不匹配（已松手/同键重按）不显示并回报 `missed`。
  横幅亮出后，仅当匹配的那次 `keyup` 到达才回报 `complied`。
- 「结束本轮」/失焦作废立即本地收起横幅并调 `round-end`；`startRound` 递增轮次令牌、
  清空旧共享状态，下一轮发送即新房间；保存配置也会停止并重置共享。
- 回报用串行队列（`drainOutbox`）按 `shown → complied` 顺序发送、失败重试，
  避免并发排空丢项。

**老师端（新增）`web/teacher.html` / `web/teacher.js` / `web/teacher.css`**
- 支持 `/t/<id>`、`/teacher.html?room=<id>` 与落地页粘贴链接/房间号三种进入方式；
  250ms 轮询渲染学生发来的本轮指导页（盲文图/点组/键帽/摆法/轮次状态徽章）。
- 实时渲染学生按住的实体键为可点键帽（含 `pressId`），点击即发「请松开」；
  有未完成提示或本轮结束时全部按钮禁用（服务端 409 兜底）；按键列表按签名缓存，
  轮询重绘不会换掉鼠标正在点击的节点。
- 每条提示显示 `已发送·待确认 / 学生已亮提示·待松开 / ✓已照做 / ✕已错过 / 已收起`
  及时间、实例号；顶部连接灯与中断重连提示。

**测试与工程**
- 新增 `tests/test_collab.py`（10 项 unittest）与 `tests/e2e_collab.cjs`
  （两个独立 Chromium 进程模拟两台电脑，35 项断言，脚本自启 `python3 -I -u server.py`）。
- `Dockerfile` 仍只 `COPY server.py` 与整个 `web/`，新页面/样式/脚本自动入镜像；
  `docker-compose.yml` 无需改端口或环境变量（同源服务 + `/t/<id>` 路由）。

## 测试与实测结果（本次交付已执行）

- `python3 -I tests/test_server.py`：**17 项全部通过**（原有规则/推荐/HTTP 套件无回归）。
- `python3 -I tests/test_collab.py`：**10 项全部通过**，覆盖房间创建/404、
  pressId 上报与非法输入清洗、串行 409、`shown→complied`、`sent→missed`、
  结束/作废收起开放提示、迟到回报幂等、以及完整 HTTP 流程与 `/t/<id>`、`teacher.js` 静态资源。
- `node tests/e2e_collab.cjs`（Playwright 1.49.1 + 真实 Chromium，两个独立浏览器进程、
  真实键盘事件）：**35 项断言全部通过（COLLAB_E2E_ALL_PASS）**，实测走通：
  学生开始→发链接→老师页渲染指导 F；老师看到带 `pressId` 的按住键；
  **正常提示**：老师点 F → 学生红横幅亮出（断言 `#nudgeBanner[data-nudge-id="1"]`
  与键帽 F）→ 老师端 `shown`、发送按钮禁用 → 学生松开那一次 → 老师端 **「已照做」**、
  横幅收起、服务端 nudge 记录指向原 pressId；第二条同键新实例同样闭环；
  **关键错过场景**：用 Playwright 路由把学生页含第 3 条 `sent` 的轮询响应扣住，
  期间学生 `up F` 再 `down F`（实例 C→D），放行旧提示后断言：老师端
  **「✕ 已错过」**、服务端 nudge#3=`missed` 且仍记录旧实例 C、当前按住为新实例 D、
  学生页**未显示**横幅且共享记录同步「已错过」；
  **失焦作废**：第 4 条已 `shown` 后派发 blur → 学生页判作废，老师端显示**「已收起」**、
  服务端房间 `roundActive=false/reason=void`；
  **下一轮新指导页**：重新开始并发送得到不同房间号，老师浏览器导航到新 `/t/<新id>`，
  旧房间保持结束，新房间内正常提示再次「已照做」；两个浏览器均无 pageerror/脚本错误。
  关键截图在 `/tmp/collab-e2e/shots/`
  （`01a-student-nudge-banner.png` 学生横幅、`01-teacher-complied.png` 已照做、
  `03-teacher-missed-repress.png` 松开重按后旧提示已错过、
  `04-teacher-dismissed-void.png` 作废收起、`05-new-round-room-comply.png` 新一轮）。
- `node tests/e2e_check.cjs`（原单页 36 项断言，最终代码上复跑）：**36 项全部通过
  （E2E_ALL_PASS）**，证明配置/判定/推荐弧线/矩阵/历史等原有功能无回归。
- 本沙箱无 Docker CLI/守护进程（`docker info` 不可用、无 `/var/run/docker.sock`），
  故未能在沙箱内 `docker compose up`；已用与容器完全一致的启动命令
  `python3 -u server.py`（Python 3.11 标准库）在 127.0.0.1:8000/8013 实测，
  并以两个真实 Chromium 进程完成双浏览器验收。Compose 文件未改动且此前已通过
  `docker compose config` 校验；在装有 Docker Engine/Desktop 的机器上
  `docker compose up --build` 后按上文「双机演示」即可。

### 本构建沙箱的限制与待完成事项

- **Docker 实机启动待在有 Docker 的环境复验**：本沙箱以非 root（uid 1001）运行、
  无 Docker 守护进程；为跑真实浏览器 E2E，已把 Playwright Chromium 装到
  `/tmp/collab-e2e`，并把 Debian 12 的 Chromium 依赖 `.deb` 解包到
  `/tmp/chromelibs/root` 以 `LD_LIBRARY_PATH` 注入（另装文泉驿正黑到
  `/tmp/collab-e2e/home/.fonts` 供截图中文渲染）。这些都在 `/tmp`，不进交付物；
  课堂机器/容器内浏览器自带字体与库（浏览器运行在老师/学生本机，不在 Python 容器里）。
- 房间/提示状态与试按证据一样**只在内存**：服务重启后房间链接失效（老师页会提示
  “链接不存在或已过期，请让学生重新发送”），下一轮重新分享即可；如要跨重启保留，
  可后续给房间加 JSON 持久化或改用 WebSocket/SSE 替代 200~250ms 轮询
  （当前轮询对教室单机、几十秒一条提示的节奏足够，且零依赖、过代理简单）。
- 链接安全模型是“知道 8 位房间号即可看/发提示”的课堂临时房间，无鉴权；
  房间号由 `secrets.token_hex(4)` 生成、24h TTL、上限 200 间。若用于真实跨网段，
  建议后续加房间口令/教师确认或走反向代理与 HTTPS。
- 局域网地址由服务端 UDP 探测 + 主机名枚举给出；Compose 默认 `8000:8000` 时
  学生页列出的 `http://<局域网IP>:8000/t/<id>` 可直接用；若把宿主机端口改成
  `8010:8000`，另一台电脑应访问 `http://<局域网IP>:8010/t/<id>`
  （学生页主链接用 `location.origin`，从学生浏览器地址复制的链接天然带正确端口）。
- 物理键按 `KeyboardEvent.code` 物理位置识别，非 QWERTY 布局按键帽字母填写的既有口径不变；
  老师端点击的是学生上报的当前按键实例，若学生页被浏览器节流/后台（轮询变慢），
  提示判定仍以学生页收到时的本地实例为准，符合题目“学生页收到后确认”的定义。
- 运行状态保存在内存中（教室单机工具足够），容器/进程重启后配置与记录回到出厂默认；
  如需持久化可后续加一个挂载卷写 JSON。
- 失败证据反映的是“按本流程完成的试按结果”；若老师操作失误（如没按全），
  工具会如实记录为失败并参与排除，因此复测与「清空记录」是课堂上的常用修正手段。
