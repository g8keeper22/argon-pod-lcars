"""Pi-hole v6 API client. All calls run in DataHub workers.

The workers share one authenticated session. Only token acquisition is
serialized. The SID travels in the X-FTL-SID header, never in a URL.
"""
import math
import threading
import time

import requests
import config


class PiHoleClient:
    def __init__(self):
        scheme = "https" if config.PIHOLE_USE_HTTPS else "http"
        self.base = f"{scheme}://{config.PIHOLE_HOST}:{config.PIHOLE_PORT}/api"
        self.verify = config.PIHOLE_VERIFY_TLS
        self._login_lock = threading.Lock()
        self._generation = 0
        self._retry_after = 0
        self.sid = None
        self.sid_expires = 0
        self.last_latency_ms = None

    def _session(self, rejected=None):
        """Renew once, including when several callers see a 401 together."""
        with self._login_lock:
            now = time.monotonic()
            if self.sid and self._generation != rejected and now < self.sid_expires:
                return self.sid, self._generation
            if now < self._retry_after:
                return None
            self.sid = None
            try:
                r = requests.post(
                    f"{self.base}/auth",
                    json={"password": config.PIHOLE_PASSWORD},
                    timeout=5, verify=self.verify, allow_redirects=False,
                )
                if not 200 <= r.status_code < 300:
                    raise ValueError("Pi-hole authentication unavailable")
                session = r.json()["session"]
                sid = session["sid"]
                validity = float(session.get("validity", 1200))
                if (not session.get("valid") or not isinstance(sid, str) or not sid
                        or not math.isfinite(validity) or validity <= 0):
                    raise ValueError("Invalid Pi-hole session")
            except (requests.RequestException, ValueError, TypeError, KeyError, OverflowError):
                # Avoid a burst of five login attempts if FTL is still starting.
                self._retry_after = time.monotonic() + 1.0
                return None
            self.sid = sid
            self.sid_expires = time.monotonic() + validity - min(60, validity / 10)
            self._generation += 1
            return sid, self._generation

    def _request(self, path, params=None, payload=None):
        """Retry once on explicit rejection. Never replay a timed-out command."""
        rejected = None
        for attempt in range(2):
            token = self._session(rejected)
            if token is None:
                return None
            sid, generation = token
            kwargs = dict(headers={"X-FTL-SID": sid}, verify=self.verify, allow_redirects=False)
            try:
                start = time.monotonic()
                if payload is None:
                    r = requests.get(self.base + path, params=params, timeout=5, **kwargs)
                else:
                    r = requests.post(self.base + path, json=payload, timeout=6, **kwargs)
                if r.status_code == 401 and attempt == 0:
                    rejected = generation
                    continue
                if not 200 <= r.status_code < 300:
                    return None
                self.last_latency_ms = (time.monotonic() - start) * 1000
                return r
            except requests.RequestException:
                return None
        return None

    def _get(self, path, params=None):
        r = self._request(path, params=params)
        if r is None:
            return None
        try:
            return r.json()
        except ValueError:
            return None

    # -- Public data pulls -------------------------------------------------

    def summary(self):
        """Queries today, blocked today, % blocked, domains on blocklist, clients."""
        data = self._get("/stats/summary")
        if not data:
            return None
        try:
            queries = data.get("queries", {})
            gravity = data.get("gravity", {})
            clients = data.get("clients", {})
            return {
                "total": queries.get("total"),
                "blocked": queries.get("blocked"),
                "percent_blocked": queries.get("percent_blocked"),
                "domains_blocked": gravity.get("domains_being_blocked"),
                "clients_active": clients.get("active"),
                "clients_total": clients.get("total"),
            }
        except Exception:
            return None

    def blocking_status(self):
        """Returns (status, timer_seconds).
        status is True (enabled), False (disabled), or None (unknown).
        timer_seconds is how long until Pi-hole auto-re-enables blocking
        (mirrors the 'timer' field set_blocking() sends), or None if
        blocking is enabled, or if it's disabled with no timer running
        (i.e. disabled indefinitely)."""
        data = self._get("/dns/blocking")
        if not isinstance(data, dict):
            return None, None
        status = data.get("blocking")
        try:
            timer = float(data.get("timer"))
            if not math.isfinite(timer) or timer < 0:
                timer = None
        except (TypeError, ValueError, OverflowError):
            timer = None
        if isinstance(status, bool):
            return status, timer if status is False else None
        if isinstance(status, str):
            lowered = status.strip().lower()
            if lowered in ("enabled", "on", "true", "1"):
                return True, None
            if lowered in ("disabled", "off", "false", "0"):
                return False, timer
        return None, None

    def top_blocked(self, count=1):
        data = self._get("/stats/top_domains", params={"blocked": "true", "count": count})
        if not data:
            return None
        try:
            domains = data.get("domains", [])
            return domains[0]["domain"] if domains else "N/A"
        except Exception:
            return None

    def top_allowed(self, count=1):
        data = self._get("/stats/top_domains", params={"blocked": "false", "count": count})
        if not data:
            return None
        try:
            domains = data.get("domains", [])
            return domains[0]["domain"] if domains else "N/A"
        except Exception:
            return None

    def top_client(self, count=1):
        data = self._get("/stats/top_clients", params={"count": count})
        if not data:
            return None
        try:
            clients = data.get("clients", [])
            if not clients:
                return "N/A"
            c = clients[0]
            return c.get("name") or c.get("ip", "N/A")
        except Exception:
            return None

    def versions(self):
        data = self._get("/info/version")
        if not data:
            return None

        def _local_version(node):
            """Pi-hole can return a component as present-but-null (e.g.
            "web": {"local": {"version": null}}) rather than omitting it.
            A plain .get(key, "N/A") only defaults on a *missing* key, so
            null would fall straight through and render as the literal
            string "None". The `or` catches both cases."""
            try:
                return ((node or {}).get("local") or {}).get("version") or "N/A"
            except Exception:
                return "N/A"

        def _update_available(node):
            """True/False if this component's response includes both a
            local and a remote version to compare, else None (unknown --
            e.g. Pi-hole couldn't reach GitHub to check, or this Pi-hole
            release doesn't expose 'remote' the way this expects). Never
            raises -- an update check failing shouldn't take down the
            whole versions() call.

            NOTE: the exact shape of 'remote' here (nesting, field name)
            is inferred from the same pattern 'local' uses elsewhere in
            this endpoint and hasn't been confirmed against a live
            instance -- same caveat as every other Pi-hole call in this
            file. If this always comes back None, check /api/docs and
            adjust the .get() chain below."""
            try:
                node = node or {}
                local_v = (node.get("local") or {}).get("version")
                remote_v = (node.get("remote") or {}).get("version")
                if not local_v or not remote_v:
                    return None
                return local_v != remote_v
            except Exception:
                return None

        try:
            v = data.get("version") or {}
            return {
                "core": _local_version(v.get("core")),
                "ftl": _local_version(v.get("ftl")),
                "web": _local_version(v.get("web")),
                "core_update": _update_available(v.get("core")),
                "ftl_update": _update_available(v.get("ftl")),
                "web_update": _update_available(v.get("web")),
            }
        except Exception:
            return None

    def gateway_ip(self):
        return config.PIHOLE_HOST

    def gravity_last_update(self):
        data = self._get("/stats/summary")
        if not data:
            return None
        try:
            gravity = data.get("gravity", {})
            ts = gravity.get("last_update")
            return float(ts) if ts is not None else None
        except Exception:
            return None

    def recent_queries(self, count=12):
        """Most recent DNS queries, newest first, for the COMMS screen.
        Pi-hole v6's query-log endpoint and status field names have
        shifted between point releases -- this makes a best effort and
        degrades to None (not a crash) if the shape doesn't match."""
        data = self._get("/queries", params={"length": count})
        if not data:
            return None
        try:
            raw = data.get("queries", [])
            out = []
            for q in raw[:count]:
                status = str(q.get("status", "")).upper()
                blocked = any(k in status for k in ("GRAVITY", "BLACK", "DENY", "REGEX", "BLOCK"))
                client = q.get("client")
                if isinstance(client, dict):
                    client_name = client.get("name") or client.get("ip") or "N/A"
                else:
                    client_name = client or "N/A"
                out.append({
                    "time": q.get("time"),
                    "domain": q.get("domain", "N/A"),
                    "client": client_name,
                    "type": q.get("type", ""),
                    "blocked": blocked,
                })
            return out
        except Exception:
            return None

    def upstream_dns(self):
        """The primary configured upstream DNS server, for Tactical.
        Pi-hole v6's config endpoint nesting has shifted between point
        releases, so this tries a couple of common shapes defensively."""
        data = self._get("/config/dns")
        if not data:
            return None
        try:
            cfg = data.get("config", data)
            dns_cfg = cfg.get("dns", cfg)
            upstreams = dns_cfg.get("upstreams")
            if isinstance(upstreams, list) and upstreams:
                return upstreams[0]
        except Exception:
            pass
        return None

    def history(self):
        """Query volume over the last 24h, for the Engineering sparkline.
        Returns a list of {"total": int, "blocked": int} points, oldest
        first, or None if unreachable."""
        data = self._get("/history")
        if not data:
            return None
        try:
            raw = data.get("history", [])
            points = []
            for entry in raw:
                total = entry.get("total")
                if total is None:
                    total = entry.get("queries", entry.get("count"))
                if total is None:
                    continue
                points.append({"total": total, "blocked": entry.get("blocked") or 0})
            return points or None
        except Exception:
            return None

    def set_blocking(self, enabled, timer=None):
        """Pi-hole handles timed reactivation on the server."""
        payload = {"blocking": enabled}
        if timer is not None:
            payload["timer"] = timer
        return self._request("/dns/blocking", payload=payload) is not None
