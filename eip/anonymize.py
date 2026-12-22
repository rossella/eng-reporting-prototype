"""Edge anonymization: a handle is resolved to a team in memory and never stored."""


class Roster:
    def __init__(self, by_team: dict):
        self._team = {h.lower(): t for t, handles in by_team.items() for h in handles}
        self.sizes = {t: len(handles) for t, handles in by_team.items()}

    def team_of(self, login):
        return self._team.get((login or "").lower())

    @staticmethod
    def is_bot(login) -> bool:
        login = (login or "").lower()
        return login.endswith("[bot]") or login.endswith("-bot") or login in ("dependabot", "renovate")
