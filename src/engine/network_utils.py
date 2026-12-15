import os
import re
import socket
import subprocess
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from urllib.parse import urlparse

import config
from src.utils import TokenBucket

TIME_MARKER = "::TIME::"

_CURL_SHORT_ERRORS: dict[int, str] = {
    6: "DNS error",
    7: "connect failed",
    28: "timeout",
    35: "TLS error",
    52: "empty reply",
    56: "connection reset",
    60: "TLS cert error",
}

_VALIDATION_SHORT_ERRORS: tuple[tuple[str, str], ...] = (
    ("http 400", "HTTP 400"),
    ("redirect", "redirect"),
    ("empty response", "empty response"),
    ("invalid http", "invalid HTTP"),
)


@dataclass(slots=True)
class CurlTestResult:
    success: bool
    return_code: int
    output: str
    time_taken: float = -1.0
    domain: str = ""

    @property
    def short_error(self) -> str:
        """Returns a concise human-readable error label for failed tests."""
        if self.success:
            return ""
        if self.return_code == 254:
            low = self.output.lower()
            return next((label for needle, label in _VALIDATION_SHORT_ERRORS if needle in low), self.output)
        return _CURL_SHORT_ERRORS.get(self.return_code, f"cURL error {self.return_code}")


@dataclass(slots=True)
class CacheEntry:
    ip_address: str
    expiry_time: float


@dataclass(slots=True)
class InFlightRequest:
    event: threading.Event = field(default_factory=threading.Event)
    result: str | None = None


class DNSCache:
    """Thread-safe DNS cache with TTL and in-flight request deduplication."""

    def __init__(self, ttl: int = 300):
        self.ttl = ttl
        self._cache: dict[str, CacheEntry] = {}
        self._in_flight: dict[str, InFlightRequest] = {}
        self._lock = threading.Lock()
        self.cache_hits = 0
        self.cache_misses = 0

    def resolve(self, domain: str) -> str | None:
        base_domain = domain.partition("/")[0].lower()
        current_time = time.monotonic()

        with self._lock:
            entry = self._cache.get(base_domain)
            if entry and current_time < entry.expiry_time:
                self.cache_hits += 1
                return entry.ip_address

            if base_domain in self._in_flight:
                in_flight = self._in_flight[base_domain]
                self.cache_hits += 1
                is_resolver = False
            else:
                in_flight = InFlightRequest()
                self._in_flight[base_domain] = in_flight
                self.cache_misses += 1
                is_resolver = True

        if is_resolver:
            try:
                ip = socket.gethostbyname(base_domain)
                with self._lock:
                    self._cache[base_domain] = CacheEntry(ip, time.monotonic() + self.ttl)
                in_flight.result = ip
            except socket.gaierror:
                in_flight.result = None
            finally:
                with self._lock:
                    self._in_flight.pop(base_domain, None)
                in_flight.event.set()
            return in_flight.result
        else:
            if not in_flight.event.wait(timeout=10.0):
                return None
            return in_flight.result

    def get_stats(self) -> dict[str, int]:
        with self._lock:
            return {"hits": self.cache_hits, "misses": self.cache_misses}


class HttpResponseValidator:
    """HTTP response validation logic."""

    _STATUS_RE = re.compile(r"HTTP/[\d\.]+\s+(\d+)")
    _LOCATION_RE = re.compile(r"^location:[ \t]*(.+)", re.IGNORECASE | re.MULTILINE)

    @staticmethod
    def _get_root_domain(domain: str) -> str:
        """Extracts root domain (last two parts) from domain or host."""
        host = domain.partition("/")[0].partition(":")[0].lower().strip(".")
        parts = host.split(".")
        return ".".join(parts[-2:]) if len(parts) >= 2 else host

    @staticmethod
    def _check_redirect(
        domain: str,
        headers: str,
        allowed_roots: frozenset[str] | None = None,
    ) -> str | None:
        """Validates redirect location if present."""
        match = HttpResponseValidator._LOCATION_RE.search(headers)
        if not match:
            return None

        location = match.group(1).strip()

        try:
            parsed = urlparse(location)
            target_host = parsed.hostname
        except ValueError:
            return f"Malformed redirect URL: {location}"

        if parsed.scheme not in ("", "http", "https") or (parsed.scheme and not target_host):
            return f"Suspicious redirect to: {location}"

        if not target_host:
            return None

        valid_roots = {HttpResponseValidator._get_root_domain(domain)}
        if allowed_roots:
            valid_roots |= allowed_roots

        if not any(target_host == root or target_host.endswith(f".{root}") for root in valid_roots):
            return f"Suspicious redirect to: {location}"

        return None

    @staticmethod
    def validate(
        domain: str,
        headers: str,
        check_redirect: bool = True,
        allowed_roots: frozenset[str] | None = None,
    ) -> str | None:
        """Validates HTTP response headers."""
        if not headers:
            return "Empty response from server"

        match = HttpResponseValidator._STATUS_RE.search(headers)
        if not match:
            return "Invalid HTTP status line"

        status = int(match.group(1))

        if status == 400:
            return "HTTP 400: Bad Request. Server likely receives fakes."

        if check_redirect and 300 <= status < 400:
            if config.REDIRECT_AS_SUCCESS:
                return None
            return HttpResponseValidator._check_redirect(domain, headers, allowed_roots)

        return None


class CurlRunner:
    """Performs curl tests with DNS caching, rate limiting and precise timing."""

    def __init__(self, dns_cache: DNSCache, rate_limiter: TokenBucket):
        self.dns_cache = dns_cache
        self.rate_limiter = rate_limiter
        self.validator = HttpResponseValidator()
        self._allowed_roots: frozenset[str] = frozenset()

    def set_allowed_domains(self, domains: Iterable[str] | None) -> None:
        """Sets allowed redirect root domains from the active preset."""
        if not domains:
            self._allowed_roots = frozenset()
            return
        self._allowed_roots = frozenset(self.validator._get_root_domain(d) for d in domains if d)

    @staticmethod
    def _split_domain(domain: str) -> tuple[str, str]:
        host, _, path = domain.partition("/")
        return host, ("/" + path if path else "")

    def _build_cmd(self, domain: str, port: int, ip: str, tls_version: str | None, http3_only: bool) -> list[str]:
        base_domain, path = self._split_domain(domain)
        protocol = "https" if port == 443 else "http"

        cmd = [
            str(config.CURL_PATH),
            "-sS",
            "-D", "-",
            "-o", os.devnull,
            "-w", f"{TIME_MARKER}%{{time_total}}",
            "-A", config.USER_AGENT,
            "--max-time", str(config.CURL_TIMEOUT),
            "--connect-to", f"{base_domain}:{port}:{ip}:{port}",
            f"{protocol}://{base_domain}{path}",
        ]

        if tls_version == "1.2":
            cmd.extend(["--tlsv1.2", "--tls-max", "1.2"])
        elif tls_version == "1.3":
            cmd.append("--tlsv1.3")
        if http3_only:
            cmd.append("--http3-only")

        return cmd

    def _parse_result(
        self,
        domain: str,
        result: subprocess.CompletedProcess,
        fallback_time: float,
        check_redirect: bool = True,
    ) -> CurlTestResult:
        if result.returncode != 0:
            err = result.stderr.strip() or f"cURL error {result.returncode}"
            return CurlTestResult(False, result.returncode, err, domain=domain)

        full_output = result.stdout.strip()
        headers, sep, time_str = full_output.rpartition(TIME_MARKER)

        if sep:
            headers = headers.strip()
            try:
                curl_time = float(time_str.replace(",", "."))
            except ValueError:
                curl_time = fallback_time
        else:
            headers = time_str
            curl_time = fallback_time

        error = self.validator.validate(
            domain,
            headers,
            check_redirect=check_redirect,
            allowed_roots=self._allowed_roots,
        )
        if error:
            return CurlTestResult(False, 254, error, domain=domain)

        return CurlTestResult(True, 0, "Success", time_taken=curl_time, domain=domain)

    def perform_test(
        self, domain: str, port: int, tls_version: str | None = None, http3_only: bool = False
    ) -> CurlTestResult:
        self.rate_limiter.wait_for_token()

        ip = self.dns_cache.resolve(domain)
        if not ip:
            base = self._split_domain(domain)[0]
            return CurlTestResult(False, 6, f"Could not resolve '{base}'", domain=domain)

        cmd = self._build_cmd(domain, port, ip, tls_version, http3_only)

        try:
            start_fallback = time.perf_counter()

            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="latin-1",
                timeout=config.CURL_TIMEOUT + 2,
                creationflags=subprocess.CREATE_NO_WINDOW,
                cwd=config.BIN_DIR,
            )

            fallback_time = time.perf_counter() - start_fallback

            return self._parse_result(
                domain,
                result,
                fallback_time,
                check_redirect=(port == 80),
            )

        except subprocess.TimeoutExpired:
            return CurlTestResult(False, 28, "Operation timed out", domain=domain)
