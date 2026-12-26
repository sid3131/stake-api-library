from __future__ import annotations

import json
import re
import threading
from collections.abc import Callable, Iterator
from functools import cached_property
from importlib.resources import files
from urllib.parse import urlencode

import websocket

from . import config
from ._generated import Casino, Mutation, Query, Subscription
from .transport import HOST, Http, StakeError

MAX_PAGE = 50


class MutationsDisabled(StakeError):
    pass


def is_mutation(query: str) -> bool:
    return bool(re.search(r"(^|})\s*mutation\b", query))


def _first_list(reply) -> list | None:
    if isinstance(reply, list):
        return reply
    if isinstance(reply, dict):
        for value in reply.values():
            if (found := _first_list(value)) is not None:
                return found
    return None


class Rest:
    """REST routes. The download ones return CSV text."""

    def __init__(self, client: Stake):
        self._c = client

    def _get(self, path: str, **params) -> str:
        qs = urlencode({k: v for k, v in params.items() if v is not None})
        return self._c.http.fetch("GET", path + (f"?{qs}" if qs else ""), headers={"content-type": "text/csv"})

    def wallet_deposits(self) -> str:
        return self._get(f"/_api/wallet/deposits/{self._c.user_id}")

    def wallet_withdrawals(self) -> str:
        return self._get(f"/_api/wallet/withdrawals/{self._c.user_id}")

    def archive(self, archive_id: str) -> list[dict]:
        """Bets for one day. Get the id from query.bet_archive."""
        return json.loads(self._get(f"/_api/archive/{archive_id}"))

    def session_history(self, *, start: str | None = None, end: str | None = None,
                        email_code: str | None = None, tfa_token: str | None = None) -> str:
        """Returns 404 on stake.com as of December 2026."""
        params = {"from": start, "to": end, "emailCode": email_code, "tfaToken": tfa_token}
        return self._get("/_api/play-session/session-history/download", **params)

    def affiliate_campaign_data(self, campaign_id: str | None = None) -> str:
        return self._get("/_api/affiliate/download/campaign-data" + (f"/{campaign_id}" if campaign_id else ""))

    def affiliate_user_data(self, campaign_id: str | None = None) -> str:
        return self._get("/_api/affiliate/download/affiliate-user-data" + (f"/{campaign_id}" if campaign_id else ""))

    def affiliate_campaign_analytics(self, **params) -> str:
        return self._get("/_api/affiliate/download/campaign-analytics", **params)

    def affiliate_referred_users(self, *, poker: bool = False, **params) -> str:
        return self._get("/_api/affiliate/download/referred-users" + ("-poker" if poker else ""), **params)

    def feature_flag(self, flag: str, *, kind: str = "boolean", default=False, attributes: dict | None = None) -> dict:
        """kind is boolean, number, string or object."""
        body = {"defaultValue": default, "attributes": {"targetingKey": self._c.user_id, **(attributes or {})}}
        return json.loads(self._c.http.fetch("POST", f"/_api/feature-flag/v1/flags/{flag}/evaluate/{kind}", body=body))


class Stake:
    """Uses the settings saved in the GUI for any value that isn't passed in."""

    def __init__(self, api_key: str | None = None, user_agent: str | None = None, cf_clearance: str | None = None,
                 *, allow_mutations: bool = False):
        given = {"api_key": api_key, "user_agent": user_agent, "cf_clearance": cf_clearance}
        values = config.load() | {k: v for k, v in given.items() if v}
        if not values.get("api_key"):
            raise StakeError("no API key")
        self.http = Http(**values)
        self.allow_mutations = allow_mutations
        self.query = Query(self)
        self.mutation = Mutation(self)
        self.subscribe = Subscription(self)
        self.casino = Casino(self)
        self.rest = Rest(self)

    @cached_property
    def _routes(self) -> dict:
        return json.loads(files(__package__).joinpath("routes.json").read_text("utf8"))

    @cached_property
    def user_id(self) -> str:
        return self.graphql("query W { user { id } }")["user"]["id"]

    def graphql(self, query: str, /, *, _name: str | None = None, **variables) -> dict:
        if not self.allow_mutations and is_mutation(query):
            raise MutationsDisabled("mutations are off, use Stake(allow_mutations=True)")
        headers = {"x-operation-type": query.split(None, 1)[0].split("{")[0] or "query"}
        if _name:
            headers["x-operation-name"] = _name
        text = self.http.fetch("POST", "/_api/v1/graphql", body={"query": query, "variables": variables}, headers=headers)
        return self._unwrap(json.loads(text))

    def request(self, method: str, path: str, body=None) -> str:
        if method.upper() != "GET" and not self.allow_mutations:
            raise MutationsDisabled(f"{method} requests are off, use Stake(allow_mutations=True)")
        return self.http.fetch(method.upper(), path, body=body)

    def _unwrap(self, reply: dict) -> dict:
        if errors := reply.get("errors"):
            raise StakeError("; ".join(e.get("message", str(e)) for e in errors), errors=errors)
        return reply.get("data", reply)

    def _operation(self, key: str, variables: dict) -> dict:
        op = self._routes["operations"][key]
        return self.graphql(op["document"], _name=op["name"], **{k: v for k, v in variables.items() if v is not None})

    def _casino(self, route: str, body: dict) -> dict:
        return self._unwrap(json.loads(self.request("POST", f"/_api/casino/{route}", body)))

    def _events(self, key: str, variables: dict, stop: threading.Event | None = None) -> Iterator[dict]:
        op = self._routes["operations"][key]
        variables = {k: v for k, v in variables.items() if v is not None}
        ws = websocket.create_connection(f"wss://{HOST}/_api/websockets", subprotocols=["graphql-transport-ws"], timeout=1)
        try:
            login = {"accessToken": self.http.headers["x-access-token"], "language": "en"}
            ws.send(json.dumps({"type": "connection_init", "payload": login}))
            while not (stop and stop.is_set()):
                try:
                    text = ws.recv()
                except websocket.WebSocketTimeoutException:
                    continue
                m = json.loads(text) if text else {"type": "closed"}
                if m["type"] == "connection_ack":
                    query = {"query": op["document"], "variables": variables}
                    ws.send(json.dumps({"id": "1", "type": "subscribe", "payload": query}))
                elif m["type"] == "ping":
                    ws.send(json.dumps({"type": "pong"}))
                elif m["type"] == "next":
                    yield self._unwrap(m["payload"])
                elif m["type"] == "complete":
                    return
                elif m["type"] != "pong":
                    raise StakeError(f"subscription {m['type']}: {m.get('payload')}")
        finally:
            ws.close()

    def paginate(self, method: Callable[..., dict], *, limit: int = MAX_PAGE, **variables) -> Iterator[dict]:
        """Go through all pages of a list query. Some lists stop at offset 1000."""
        offset = 0
        while True:
            rows = _first_list(method(offset=offset, limit=limit, **variables))
            if rows is None:
                raise StakeError("no list in the reply")
            yield from rows
            if len(rows) < limit:
                return
            offset += limit
