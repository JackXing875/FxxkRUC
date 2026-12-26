"""把查分和选课放到服务器上运行：搬过去，看着那边，再搬回来。

最要紧的是同一时刻只有一处在运行。每走一步之前先把打算记下来（见 ``place.py``），程序中途
退出或者断了网，下次接着做完；没有确定那边停下之前，这台电脑上不会自己开始。

搬好以后，和服务器打交道的只有这里的一个后台线程，页面上点了什么，都是改一下打算再叫醒它。
"""

from __future__ import annotations

import contextlib
import json
import logging
import socket
import time
from collections.abc import Iterator
from dataclasses import replace
from threading import BoundedSemaphore, Event, Lock, Thread
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit

from ruc_score import __version__, awake
from ruc_score.config import Config
from ruc_score.errors import NotifyError, RucScoreError, ServerError
from ruc_score.monitor import Result, Status, nap
from ruc_score.notify import Message
from ruc_score.notify.desktop import Desktop
from ruc_score.remote import carry, deploy
from ruc_score.remote.https import HTTPS
from ruc_score.remote.link import Link, NotRunning, Reply
from ruc_score.remote.place import Phase, Place, forget
from ruc_score.remote.setup_job import Setup
from ruc_score.remote.ssh import Address, Key, LoginRefused, Unfamiliar

log = logging.getLogger(__name__)

FOLLOW_SECONDS = 20
"""多久看一次服务器上的情况。页面开着的时候，页面自己会问得更勤。"""
COPY_SECONDS = 10 * 60
"""多久在这台电脑上留一份底。"""
RETRY_SECONDS = (5, 120)
"""连不上时，从隔几秒再试，到最多隔多久。"""
SELDOM_SECONDS = 600
"""要等本人处理的，偶尔看一眼有没有变化就行。"""
ALARM_SECONDS = 10 * 60
"""连不上这么久，就弹个通知。"""
AT_ONCE = 4
"""页面上的操作，同时最多转几个。面板自己的线程有限，不能都耗在等服务器上。"""
NOTES_AT_ONCE = 5
"""一次最多弹几条那边来的通知。"""

LinkState = Literal[
    "connecting",
    "ok",
    "lost",
    "down",
    "gone",
    "refused",
    "taken",
    "shared",
    "updating",
    "older",
    "newer",
]
"""
``lost``      连不上，还在不停地试
``down``      连得上，但那边的程序没能启动，还在不停地试
``gone``      那边没有我们的程序了，肯定没有在运行
``refused``   不让登录了，不知道里面怎么样
``taken``     已经由另一台电脑接手了
``shared``    这边已经接着运行了，那边的还没有停，因为另一台电脑也连着它
``updating``  正在把那边更新到这台电脑上的版本
``older``     没能更新，那边还是旧版本在运行
``newer``     那边的版本更新，要先更新这台电脑上的
"""


CONNECTING = "正在连接服务器"
STARTING = "正在启动服务器上的程序"
PLIGHT = {
    "connecting": CONNECTING,
    "lost": "连不上服务器",
    "down": "服务器上没有在运行",
    "gone": "服务器上没有在查分了",
    "refused": "登录不了服务器",
    "taken": "已经由另一台电脑接手",
    "shared": "服务器上的也还在运行",
    "updating": "正在更新服务器上的程序",
    "older": "服务器上还是旧版本",
    "newer": "服务器上已经是新版本",
}
CHANGED = "情况已经变了，请看看页面上现在的内容"
HALFWAY = "正搬到一半，两边可能都没有在运行"
ANOTHER = (
    "服务器上现在运行的，是从另一台电脑搬来的，没有动它。"
    "两边都运行会互相挤掉登录，也可能各选各的课，最好只留一边"
)


class Here(Protocol):
    """这台电脑上的查分和选课，见 :class:`ruc_score.web.panel.Panel`。"""

    @property
    def config(self) -> Config: ...

    def halt(self) -> None:
        """停下来。确定停住了才返回，停不住就抛出 :class:`ServerError`。"""

    def resume(self, config: Config | None = None) -> None:
        """用保存的内容重新开始。"""

    def mirror(self, config: Config) -> None:
        """那边的设置变了，这边显示的也跟着变。"""

    def changed(self, result: Result | None = None) -> None:
        """那边有了新情况，图标要跟着变。"""


class Server:
    def __init__(self, here: Here) -> None:
        self._here = here
        self._home = here.config.home
        self.place = Place.load(self._home)
        """``None`` 就是一直在这台电脑上运行。"""
        self.setup: Setup | None = None
        self.https = HTTPS(self)
        self.link: LinkState = "connecting"
        self.problem = ""
        self.doing = ""
        """正在做的一步，显示在页面上。"""
        self.behind = False
        """服务器上的版本更新，要先更新这台电脑上的才搬得回来。"""
        self.confirmed_at = 0.0
        """最近一次确定那边在运行的时间。"""
        self.last_result: Result | None = None
        self._latest: dict[str, Any] | None = None
        self._link: Link | None = None
        self._changing = Lock()
        """改 ``place`` 和这台电脑上的记录时要拿着它，免得后台做到一半，本人又点了别的。"""
        self._taking = Lock()
        self._wake = Event()
        self._stopping = Event()
        self._failures = 0
        self._lost_at = 0.0
        self._warned = ""
        """已经弹过通知，说现在是什么情况。"""
        self._copy_at = 0.0
        self._checked_at: float | None = None
        self._shown: set[tuple[float, str]] = set()
        self._slots = BoundedSemaphore(AT_ONCE)
        self._unfit: dict[str, str] = {}
        """那边启动不了新版本：{那边现在的版本: 原因}。每试一次都要停一阵，本人点了才再试。"""

    @property
    def config(self) -> Config:
        return self._here.config

    @property
    def away(self) -> bool:
        """现在不在这台电脑上运行。"""
        return self.place is not None and self.place.away

    def start(self) -> None:
        if self.place:
            self._begin(self.place)

    def stop(self) -> None:
        """这台电脑上的程序要退出了。服务器上的照常运行。"""
        self._stopping.set()
        self._wake.set()

    def nudge(self) -> None:
        """不等了，现在就看一次。"""
        self._wake.set()

    def retry(self) -> None:
        """本人点了「再试」。"""
        self._unfit.clear()
        if self.place:
            self.doing = CONNECTING
        self.nudge()

    # ---- 给页面和图标看的 ----

    def view(self) -> dict[str, Any]:
        place = self.place
        if place is None:
            return {"phase": "here", "problem": self.problem}
        return {
            "phase": place.phase,
            "link": self.link,
            "host": str(Address(place.host, place.port, place.user)),
            "user": place.user,
            "stopped": place.stopped,
            "behind": self.behind,
            "problem": self.problem,
            "doing": self.doing,
            "confirmed_at": self.confirmed_at,
        }

    @property
    def reachable(self) -> bool:
        """在那边运行，而且现在连得上。"""
        return self.place is not None and self.place.phase == "there" and self.link == "ok"

    @property
    def running(self) -> bool:
        """知道那边正在运行。"""
        there = self.place is not None and self.place.phase == "there"
        return there and self.link in {"ok", "updating", "older", "newer"}

    @property
    def plight(self) -> str:
        """现在看不到那边的情况，或者那边没有在运行的话，是怎么回事。没事就是空的。"""
        phase = self.place.phase if self.place else "left"
        if phase in {"moving", "leaving"} and self.link != "taken":
            if self.link in {"lost", "gone", "refused"}:
                return HALFWAY
            return "正在搬到服务器上" if phase == "moving" else "正在搬回这台电脑"
        return "" if phase == "left" else PLIGHT.get(self.link, "")

    def latest(self) -> dict[str, Any] | None:
        """服务器上的面板现在显示的内容。连不上就是 ``None``。"""
        if self.link != "ok":
            return None
        if self.reachable and self._link:
            try:
                self._take(self._link.ask("GET", "/api/state", timeout=5))
            except ServerError:
                self.nudge()  # 让后台去弄清楚是怎么回事
        return self._latest

    def unseen(self) -> int | None:
        """那边有几门课的变动还没看过。还没连上过就是 ``None``。"""
        if self._latest is None:
            return None
        fresh = [entry for entry in self._latest["history"] if entry["unseen"]]
        return len({change["course"]["id"] for entry in fresh for change in entry["changes"]})

    def signed_in(self) -> bool | None:
        return None if self._latest is None else self._latest["account"] is not None

    def diagnose(self) -> list[dict[str, str]]:
        """让那边诊断一下自己。结果是要贴给别人看的，里面不写服务器的地址。"""
        host = self.place.host if self.place else ""
        try:
            reply = self.relay("POST", "/api/doctor", timeout=150)
            if reply.status != 200:
                raise ServerError(f"服务器上的面板出错了（{reply.status}）")
        except ServerError as exc:
            detail = str(exc).replace(host, "服务器") if host else str(exc)
            return [{"level": "failed", "name": "服务器", "detail": detail}]
        return [
            {"level": "ok", "name": "服务器", "detail": "连得上，下面是在它上面检查的"},
            *json.loads(reply.body),
        ]

    # ---- 本人点的 ----

    def relay(self, method: str, target: str, body: bytes = b"", *, timeout: float) -> Reply:
        """把页面上的操作转给那边的面板。"""
        if self.place and self.place.phase != "there":
            raise ServerError("正在搬，搬好了再操作")
        if self.link != "ok" or self._link is None:
            raise ServerError(self.problem or "正在连接服务器，稍等一下再试")
        if not self._slots.acquire(blocking=False):
            raise ServerError("前面的操作服务器还没有做完，等一下再试")
        try:
            reply = self._link.ask(method, target, body, timeout=timeout)
        finally:
            self._slots.release()
        if method != "GET":
            self._copy_at = 0.0
            self.nudge()
        return reply

    def configure_https(self, body: dict[str, Any]) -> dict[str, Any]:
        with self._changing:
            if body.get("action") == "progress":
                return {"running": self.https.busy, "note": self.https.note}
            if self.https.busy:
                raise ServerError("正在检测或部署 HTTPS，请等待完成")
            place, link = self.place, self._link
            if not place or not link or not self.reachable:
                raise ServerError("请先连接当前托管服务器")
            self.https.busy = True
            self.https.note = "正在读取手机入口"
        try:
            return self.https.request(place, link, body)
        finally:
            self.https.busy = False

    def check_soon(self) -> None:
        """在图标上点了「立即检查」。"""
        try:
            self.relay("POST", "/api/check", timeout=15)
        except ServerError as exc:
            self._here.changed(Result(Status.UNREACHABLE, str(exc)))

    def set_up(
        self,
        address: Address,
        fingerprint: str,
        password: str,
        key: Key | None,
        *,
        with_password: bool = False,
    ) -> None:
        with self._changing:
            if self.setup and self.setup.running:
                raise ServerError("前一次还没有做完，稍等一下")
            if self.place:
                left = self.place.phase == "left"
                hint = "上次那台服务器上的程序还没有删掉，等它删掉再试"
                raise ServerError(hint if left else "已经放在一台服务器上了")
            self.problem = ""
            self.setup = Setup(self, address, fingerprint, password, key, with_password)
        self.setup.start()

    def answer(self, choice: str) -> None:
        if self.setup:
            self.setup.answer(choice)

    def dismiss_setup(self) -> None:
        """看过结果了，或者装到一半不想装了。"""
        if self.setup:
            self.setup.cancel()
            if not self.setup.running:
                self.setup = None

    def bring_back(self) -> None:
        """搬回这台电脑。"""
        with self._clicked("there") as place:
            self.place = place.turn("leaving", self._home)

    def stay(self) -> None:
        """又不想搬回来了。"""
        with self._clicked("leaving") as place:
            self.place = place.turn("there", self._home)

    def give_up(self) -> None:
        """服务器不用了，或者连不上了，就在这台电脑上接着运行。

        那边要是还开着，可能仍在运行，所以记录先留着，等连得上了再去停掉。
        """
        if self.link == "ok":
            raise ServerError("服务器连得上，请用「搬回这台电脑」")
        with self._clicked("moving", "there", "leaving") as place:
            if place.phase != "moving":
                self._pause_picks()  # 先做这个：万一没有做成，就什么也还没有改
            self.place = place.turn("left", self._home)
        self._here.resume()

    def remove_anyway(self) -> None:
        """这边已经接着运行了，另一台电脑还连着服务器上的，本人要把它也停掉。"""
        with self._clicked("left") as place:
            self.place = replace(place, everyone=True).save(self._home)

    def forget(self) -> None:
        """那边的程序不用管了：服务器已经退掉，或者重装过了。"""
        with self._changing:
            if self.place and self.place.phase == "left":
                forget(self._home)
                self.place, self.problem = None, ""
        self._wake.set()

    @contextlib.contextmanager
    def _clicked(self, *expected: Phase) -> Iterator[Place]:
        """给出现在的打算，由本人点的改掉它。已经不是页面上那时的情况了，就不改。"""
        with self._changing:
            if self.https.busy:
                raise ServerError("请等 HTTPS 部署结束后再搬迁")
            if self.place is None or self.place.phase not in expected:
                raise ServerError(CHANGED)
            yield self.place
            self.doing = CONNECTING
        self._wake.set()

    def _pause_picks(self) -> None:
        """留的底可能不是最新的，也许那边已经选上了。先停着，等本人核对过再开始。"""
        with carry.pick_store(self.config).update() as picks:
            if picks.on and picks.waiting:
                picks.on = False
                picks.log(time.time(), "清单", "从服务器搬回来，先停着。核对一下再点「开始」")

    # ---- 由 Setup 调用 ----

    def tell(self, title: str, text: str) -> None:
        _present(title, f"{text.rstrip('。')}。点这里看看。")

    def move(self, place: Place) -> None:
        """这台电脑上停下，换到服务器上运行。"""
        try:
            self._here.halt()
            with self._changing:
                self.place = place.save(self._home)
        except Exception:
            self._here.resume()
            raise
        if place.phase == "there":  # 连上的是原来就在运行的那一份，这台电脑上的登录不要了
            carry.leave_login(self.config)
        self._begin(place)

    def tidy(self, place: Place) -> None:
        """没有搬成，把已经装上的删掉。"""
        with self._changing:
            self.place = replace(place, stopped=True).turn("left", self._home)
        self._begin(self.place)

    # ---- 后台 ----

    def _begin(self, place: Place) -> None:
        self._link = Link(place, self.config)
        self._unfit.clear()
        self.link, self.problem, self.doing = "connecting", "", ""
        self._forget_troubles()
        self.behind = False
        self._copy_at, self._latest, self._checked_at = 0.0, None, None
        self.last_result = None
        Thread(target=self._run, args=(self._link,), name="server", daemon=True).start()

    def _run(self, link: Link) -> None:
        while not self._stopping.is_set():
            self._wake.clear()
            place = self.place
            if link is not self._link or place is None:
                break
            try:
                wait = self._turn(link, place)
            except Exception as exc:  # 例如硬盘满了，连出了什么事都记不下来
                log.error("和服务器打交道时发生意外", exc_info=exc)
                self.doing, wait = "", RETRY_SECONDS[1]
            before = time.time()
            nap(lambda until=before + wait: until, self._wake, time.time)  # type: ignore[misc]
            if time.time() - before > wait + 60:  # 电脑刚睡醒，原来的连接多半已经没用了
                link.drop()
        link.drop()

    def _turn(self, link: Link, place: Place) -> float:
        """该做什么做一步，返回过多少秒再来。"""
        if self.link != "ok":
            self.doing = CONNECTING
        try:
            wait = self._step(link, place)
        except Exception as exc:
            wait = self._failed(link, place, exc)
        self.doing = ""
        self._here.changed()
        return wait

    def _failed(self, link: Link, place: Place, exc: Exception) -> float:
        """这一步没有做成。看看是怎么回事，返回过多少秒再来。"""
        if not isinstance(exc, RucScoreError):
            log.error("和服务器打交道时发生意外", exc_info=exc)
        if not isinstance(exc, _ANSWERED):
            link.drop()
        if self.place is None or self.place.phase != place.phase:  # 本人刚点了别的，以本人的为准
            return 0
        if isinstance(exc, deploy.NotInstalled | deploy.Taken | LoginRefused | Unfamiliar):
            return self._shut_out(place, exc)
        if isinstance(exc, deploy.Shared):
            self.link, self.problem = "shared", str(exc)
            self._warn(PLIGHT["shared"], str(exc))
            return SELDOM_SECONDS
        if isinstance(exc, _Mismatch) and place.phase == "there":
            self.link, self.problem = exc.link, str(exc)
            self.confirmed_at = time.time()  # 版本不一样，不过照常在运行
            self._forget_troubles()
            return SELDOM_SECONDS
        if isinstance(exc, _Mismatch):
            with self._still(place) as still:
                if still:  # 数据可能对不上，先不搬
                    self.place, self.link = place.turn("there", self._home), "connecting"
            return 0
        return self._lost(place, str(exc) or type(exc).__name__, down=isinstance(exc, _Down))

    def _step(self, link: Link, place: Place) -> float:
        if place.phase == "there":
            return self._follow(link, place)
        awake.hold(True)  # 搬到一半最好别睡着，那样哪边都没有在运行
        try:
            if place.phase == "moving":
                self._arrive(link, place)
            elif place.phase == "leaving":
                self._return(link, place)
            else:
                self._clean_up(link, place)
        finally:
            awake.hold(False)
        return 0

    @contextlib.contextmanager
    def _still(self, place: Place) -> Iterator[bool]:
        """给出打算是不是还没变。做这一步的时候，本人可能点了别的，那就以本人的为准。"""
        with self._changing:
            yield self.place is place

    def _insist_wanted(self, place: Place) -> None:
        """要让那边开始运行之前看一眼。本人刚说了不等它，这边已经在运行，就不能再让它开始。"""
        with self._still(place) as still:
            if not still:
                raise ServerError(CHANGED)

    def _arrive(self, link: Link, place: Place) -> None:
        """搬过去。断在中间的话，从头再来一次也不要紧。"""
        connection, build = link.connection(), deploy.package()[0]
        if place.removing:  # 还登录得了，说明上次没有删完，那就重新搬
            place = self._note(place, removing=False) or place
        self.doing = "正在把记录搬过去"
        deploy.install(connection, deploy.examine(connection), self._say)
        data = carry.pack(self.config, login=True, password=place.with_password)
        self._insist_wanted(place)
        self.doing = STARTING
        try:
            link.do("begin", build, data=data, over=place.over)
        except deploy.Refused as exc:  # 确定搬过去的没有在运行，这边才能接着运行
            self._delete(link, place, f"没有搬成。{exc}")
            return
        with self._still(place) as still:
            if still:
                self.place = place.turn("there", self._home)
                self.link = "connecting"
                carry.leave_login(self.config)

    def _return(self, link: Link, place: Place) -> None:
        self.doing = "正在停下服务器上的程序"
        theirs = link.do("status")["version"]
        if _newer(theirs):
            raise _Mismatch("newer", theirs)
        data = link.do("stop")["data"]
        self.doing = "正在把记录搬回来"
        with self._still(place) as still:
            if still:
                config = carry.unpack(self.config, data)
                self.place = replace(place, stopped=True).turn("left", self._home)
        if still:
            self._here.resume(config)

    def _clean_up(self, link: Link, place: Place) -> None:
        self._delete(link, place)

    def _delete(self, link: Link, place: Place, problem: str = "") -> None:
        """让那边全部删掉，以后只在这台电脑上运行。"""
        connection = link.connection()
        self.doing = "正在删掉服务器上的程序"
        noted = self._note(place, removing=True)
        if noted is None:
            return
        try:
            ours = link.remove(connection, everyone=place.everyone)
        except deploy.Refused:  # 没有删成，已经说明了原因
            self._note(noted, removing=False)
            raise
        if not ours and not place.stopped:
            problem = "。".join(filter(None, [problem, ANOTHER]))
        self._end(noted, problem)

    def _end(self, place: Place, problem: str = "") -> None:
        """那边没有要管的了，以后只在这台电脑上运行。"""
        with self._still(place) as still:
            if still:
                forget(self._home)
                self.place, self.problem = None, problem
        if still and place.away:
            self._here.resume()
        if still and problem:  # 本人多半已经去做别的了，还以为都办好了
            title = "还在这台电脑上运行" if place.away else PLIGHT["shared"]
            self._warn(title, problem)

    def _note(self, place: Place, *, removing: bool) -> Place | None:
        """在记录里添一笔，返回新的。本人刚点了别的，就以本人的为准，返回 ``None``。"""
        with self._still(place) as still:
            if still:
                self.place = place = replace(place, removing=removing).save(self._home)
        return place if still else None

    def _follow(self, link: Link, place: Place) -> float:
        """看看那边现在怎么样。"""
        if self.link != "ok":
            self._same_version(link, place)
        try:
            reply = link.ask("GET", "/api/state")
        except NotRunning:
            self._start(link, place)
            reply = link.ask("GET", "/api/state")
        self._take(reply)
        self._copy(link, place)
        busy = self._latest and self._latest["monitor"]["activity"] == "checking"
        return 2 if busy else FOLLOW_SECONDS

    def _start(self, link: Link, place: Place) -> None:
        """那边没有在运行的话，让它运行。"""
        self._insist_wanted(place)
        self.doing = STARTING
        try:
            link.do("start")
        except deploy.Refused as exc:
            raise _Down(str(exc)) from None

    def _copy(self, link: Link, place: Place) -> None:
        """隔一阵，在这台电脑上留一份底。"""
        if time.time() - self._copy_at < COPY_SECONDS:
            return
        try:
            data = link.do("export")["data"]
        except deploy.Refused as exc:  # 那边照常在运行，过一阵再留
            log.warning("没能在这台电脑上留一份底：%s", exc)
        else:
            with self._still(place) as still:
                if still:
                    self._here.mirror(carry.unpack(self.config, data))
        self._copy_at = time.time()

    def _same_version(self, link: Link, place: Place) -> None:
        """两边的程序要一样，页面才对得上。那边旧了就更新它。"""
        there, build = link.do("status"), deploy.package()[0]
        self.behind = _newer(there["version"])
        if there["build"] == build:
            return
        if self.behind:
            hint = _Mismatch("newer", there["version"])
            try:
                self._start(link, place)  # 换不了版本，那边的也要接着运行
            except _Down as exc:
                raise _Down(f"{exc}。{hint}") from None
            raise hint
        problem = self._unfit.get(there["build"]) or self._update(link, there["build"], build)
        if problem:
            self._start(link, place)
            self._copy(link, place)
            raise _Mismatch("older", there["version"], problem)

    def _update(self, link: Link, before: str, build: str) -> str:
        """更新那边的程序。更新不了就返回原因。"""
        self.link, self.doing = "updating", "正在更新服务器上的程序"
        try:
            connection = link.connection()
            deploy.install(connection, deploy.examine(connection), self._say)
        except deploy.Refused as exc:  # 还没有动原来的，下次再试也不碍事
            return str(exc)
        try:
            link.do("switch", build)
        except deploy.Refused as exc:
            self._unfit[before] = str(exc)
        return self._unfit.get(before, "")

    def _take(self, reply: Reply) -> None:
        """记下那边的情况，有要在电脑上弹出来的就弹。"""
        if reply.status != 200:
            raise ServerError(f"服务器上的面板出错了（{reply.status}）")
        found: dict[str, Any] = json.loads(reply.body)
        if self.place is None or found.pop("move") != self.place.move:
            raise deploy.Taken("服务器上现在运行的，是从另一台电脑搬来的")
        with self._taking:  # 页面和后台可能同时在问
            for note in found.pop("notes", [])[-NOTES_AT_ONCE:]:
                mark = (float(note["at"]), str(note["title"]))
                if mark not in self._shown:
                    self._shown.add(mark)
                    _present(mark[1], str(note["text"]))
            self._latest, self.confirmed_at = found, time.time()
            self.link, self.problem = "ok", ""
            self._forget_troubles()
            monitor, before = found["monitor"], self._checked_at
            self._checked_at = monitor["checked_at"]
        if monitor["status"]:
            self.last_result = Result(Status(monitor["status"]), str(monitor["problem"]))
        if before not in {None, monitor["checked_at"]}:
            self._here.changed(self.last_result)

    def _forget_troubles(self) -> None:
        """现在好好的。以后再出事，要重新算、重新提醒。"""
        self._failures, self._lost_at, self._warned = 0, 0.0, ""

    def _lost(self, place: Place, problem: str, *, down: bool = False) -> float:
        self.link, self.problem = "down" if down else "lost", problem
        self._failures += 1
        if place.phase == "left":
            return SELDOM_SECONDS
        now = time.time()
        self._lost_at = self._lost_at or now
        if down:
            self._warn(PLIGHT["down"], problem)
        elif now - self._lost_at > ALARM_SECONDS and not self._warned and self._online():
            unsure = "不知道查分和选课还在不在运行"
            self._warn(PLIGHT["lost"], unsure if place.phase == "there" else HALFWAY)
        first, longest = RETRY_SECONDS
        return float(min(first * 2 ** min(self._failures - 1, 8), longest))

    def _shut_out(self, place: Place, reason: ServerError) -> float:
        """再试也没有用，要由本人决定怎么办。"""
        link: LinkState = "refused"
        if isinstance(reason, deploy.NotInstalled):
            link = "gone"
        if isinstance(reason, deploy.Taken):
            link = "taken"
        before = self.link
        if place.removing and isinstance(reason, LoginRefused):  # 钥匙是最后删的，它没了就是删完了
            self._end(place, "没有搬成，服务器上的已经删掉了" if place.away else "")
            return 0
        if (
            place.phase == "left"
            and isinstance(reason, LoginRefused)
            and before in {"gone", "taken"}
        ):
            self._end(place)  # 那边早就没有我们的了，也就没有要删的
            return 0
        if place.phase == "left":
            self.link, self.problem = link, str(reason)
            return SELDOM_SECONDS
        if link == "refused" and before in {"gone", "taken"}:  # 早就知道是怎么回事了
            return SELDOM_SECONDS
        self.link, self.problem = link, str(reason)
        with contextlib.suppress(RucScoreError, OSError):  # 正好点了别的，或者一时写不了，下次再来
            if place.phase == "leaving" and link == "gone":  # 那边不可能还在运行，用留的底接着来
                self.give_up()
                return 0
            if place.phase == "leaving" and link == "taken":
                self.stay()
        self._warn(PLIGHT[link], str(reason))
        return SELDOM_SECONDS

    def _warn(self, title: str, text: str) -> None:
        """弹个通知。同一个情况只说一次，好了以后又变成这样才再说。"""
        if title != self._warned:
            self._warned = title
            _present(title, f"{text}。点这里看看。")

    def _online(self) -> bool:
        """这台电脑自己有没有网。没有的话，连不上不能怪服务器。"""
        school = urlsplit(self.config.cas_url)
        port = school.port or (443 if school.scheme == "https" else 80)
        try:
            socket.create_connection((school.hostname or "", port), timeout=5).close()
        except OSError:
            return False
        return True

    def _say(self, text: str) -> None:
        self.doing = text


class _Down(ServerError):
    """连得上服务器，但那边的程序没能启动。"""


class _Mismatch(ServerError):
    """两边的版本不一样，又没能弄成一样。"""

    def __init__(self, link: LinkState, theirs: str, problem: str = "") -> None:
        message = f"服务器上的已经是新版本 {theirs}，请把这台电脑上的 {__version__} 也更新了"
        if link == "older":
            message = f"服务器上的还是旧版本 {theirs}，没能更新：{problem}"
        super().__init__(message)
        self.link = link


_ANSWERED = (
    deploy.Refused,
    deploy.Taken,
    deploy.Shared,
    deploy.NotInstalled,
    _Down,
    _Mismatch,
)
"""服务器答了话，所以连接还是好的。"""


def _present(title: str, text: str) -> None:
    """在这台电脑上弹出通知。内容来自服务器的，只当文字看，不带链接。"""
    title, text = title[:80], text[:240]
    with contextlib.suppress(NotifyError):
        Desktop({}).send(Message(title, text, text, text))


def _newer(theirs: str) -> bool:
    """服务器上的比这台电脑上的新。"""

    def numbers(version: str) -> list[int]:
        return [int(part) for part in version.split(".") if part.isdigit()]

    return numbers(theirs) > numbers(__version__)
