"""与学校系统打交道的部分：统一身份认证（CAS）与教务系统。"""

from ruc_score.client.cas import CasClient, LoginPage, WeChatLogin
from ruc_score.client.courses import CourseCenter
from ruc_score.client.http import Http
from ruc_score.client.jw import JwClient
from ruc_score.client.ruc import RucClient, Session
from ruc_score.client.timetable import Timetables

__all__ = [
    "CasClient",
    "CourseCenter",
    "Http",
    "JwClient",
    "LoginPage",
    "RucClient",
    "Session",
    "Timetables",
    "WeChatLogin",
]
