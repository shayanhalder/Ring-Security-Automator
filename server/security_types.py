from enum import Enum


class AuthorizedMembers(Enum):
    SHAYAN = "SHAYAN"
    SOHINI = "SOHINI"
    SUDESHNA = "SUDESHNA"
    PALLAB = "PALLAB"


class SecurityStatus(Enum):
    AWAY = "Away"
    DISARMED = "Disarmed"
    HOME = "Home"
    UNKNOWN = "Unknown"


STATUS_DISPLAY = {
    SecurityStatus.AWAY: "Armed away",
    SecurityStatus.DISARMED: "Disarmed",
    SecurityStatus.HOME: "Armed home",
    SecurityStatus.UNKNOWN: "Unknown",
}
