"""
Game instance manager.

The interactive launcher (``launch_client.py``) serves one shared *control
plane* and, behind it, one **game instance per player**. Sharing a single
authoritative process between players is not possible: the game server keeps
its world, mods, tick loop and connections in module-level globals, so two
players in one process would literally share a world and a player table.

How an instance comes into being
--------------------------------
Instances are **forked child processes**. The child inherits the launcher's
already-warm interpreter (no exec, so a Jupyter/Colab kernel still survives) and
runs its own independent copy of ``server.core`` — its own app, registry, game
state, tick loop and mods, in its own memory. Isolation is therefore total by
construction, and never depends on in-process bookkeeping getting it right.

Cost is roughly one interpreter per live instance, which is why the number of
instances is bounded (``max_instances``) and idle ones are reaped.

Routing
-------
The control plane owns the only port the world sees. Each instance binds its
own **loopback** port, which is never advertised:

    http://<public host>:<port>/lane/<token>/...   -> instance's own port
    http://<public host>:<port>/                   -> starts a game, redirects there
    http://<public host>:<port>/api/...            -> control-plane JSON

There is no launcher page: opening the lobby URL allocates an instance and
redirects into it, and the only menu is the in-game one. A game link carries
the token in the path (``/lane/<token>/``), so the control plane is also the
only place that knows which games are live, and it can answer "that game has
ended" instead of leaving a player on a dead WebSocket.

Because the lane's page is served under ``/lane/<token>/``, the client needs to
know that prefix or its relative asset requests and its console-log socket
would resolve against the control plane. The HTML response is rewritten to
inject ``window.__PROTEAN_BASE`` for exactly that.
"""
import os, sys, socket, signal, threading, time, secrets, json, queue, select
from urllib.parse import urlsplit

from . import netinfo

# -- Name generation -----------------------------------------------------------
# Instance tokens are player-facing (they travel in a shared link), so they are
# two memorable words from short lists rather than a raw random string. The
# entropy is ~26 bits, which is the strength of a private link, not a password;
# nothing of value is protected by knowing a token beyond joining that game.
_ADJECTIVES = (
    "amber", "brave", "calm", "clever", "cosmic", "crisp", "dusky", "eager",
    "frozen", "gentle", "golden", "happy", "hidden", "ivory", "jolly", "keen",
    "lively", "lucky", "mellow", "misty", "noble", "polar", "quiet", "rapid",
    "rustic", "silent", "silver", "sunny", "swift", "tidal", "velvet", "witty",
)
_NOUNS = (
    "otter", "falcon", "cedar", "comet", "harbor", "lantern", "meadow", "pebble",
    "quartz", "raven", "river", "sequoia", "summit", "thunder", "valley", "willow",
    "anchor", "beacon", "canyon", "delta", "ember", "fjord", "glacier", "hollow",
    "island", "juniper", "kestrel", "lagoon", "meteor", "nimbus", "orchid", "prairie",
)


def _new_token():
    """Return a fresh, human-readable instance token.

    :return: e.g. "frozen-otter-a3f2"
    """
    return "{}-{}-{}".format(
        secrets.choice(_ADJECTIVES),
        secrets.choice(_NOUNS),
        secrets.token_hex(2),
    )


def find_free_port(host="127.0.0.1", start=8001, taken=None):
    """Find a port that is free HERE and not already claimed by this supervisor.

    ``taken`` matters in addition to the bind test: a forked child binds its
    own port a few milliseconds after the supervisor chooses it, so between the
    two the OS still reports the port free and a second allocation would pick
    the same number for a different player.

    :param host: Address to test the port on
    :param start: First port to try
    :param taken: Set of ports already assigned to instances
    :return: A free port number
    :raises RuntimeError: if 500 consecutive ports are unavailable
    """
    taken = taken or set()
    for port in range(start, start + 500):
        if port in taken:
            continue
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind((host, port))
            except OSError:
                continue
        return port
    raise RuntimeError(f"No free port found in {start}..{start + 500} for a game instance")


# -- Instance record -----------------------------------------------------------
class Instance:
    """One live game server: a forked child process speaking the game protocol.

    The supervisor never talks to the instance over its socket; it only needs to
    know how to route HTTP requests to it, whether the child is still alive, and
    when it was last used.
    """

    __slots__ = ("token", "pid", "port", "created_at", "last_active", "child_exit")

    def __init__(self, token, pid, port):
        self.token = token
        self.pid = pid
        self.port = port
        now = time.time()
        self.created_at = now
        self.last_active = now
        # Set by the internal reader thread when the child is reaped, so the
        # reaper can distinguish "died on its own" from "still running".
        self.child_exit = None

    def touch(self):
        """Mark this instance as recently used (called on every routed request)."""
        self.last_active = time.time()

    def alive(self):
        """Return True if the child process has not exited.

        Asked of the OS rather than of a flag: nothing sets ``child_exit``, so
        a flag would report a crashed game as alive forever. ``waitpid(WNOHANG)``
        answers for any child of this process and reaps it in the same call, so
        a dead game's process entry does not linger as a zombie for the life of
        the launcher.

        :return: True while the child is still running
        """
        try:
            done, _ = os.waitpid(self.pid, os.WNOHANG)
        except ChildProcessError:
            # Already collected, or not our child: either way it is not running
            # for us any more.
            return False
        except OSError:
            # Let the caller stay optimistic; the idle reaper still bounds this.
            return True
        return done == 0

    def share_links(self, lobby_port, scheme="ws"):
        """Return the addresses another player can use to join THIS game.

        The instance listens on loopback, so a guest never talks to its port
        directly. Every shareable address therefore points at the lobby's lane
        route, which the lobby proxies through to this instance.

        More than one address is returned because a multi-homed machine has no
        single right answer: the link is only useful if the other player can
        reach the interface it names, and only a human knows which that is.
        Loopback is included last so the link still works for testing on the
        same machine.

        :param lobby_port: Port the lobby listens on (the port guests connect to)
        :param scheme: "ws" for LAN/plain, "wss" when the lobby is behind TLS
        :return: List of {"label", "url"} dicts, best candidate first
        """
        path = f"/lane/{self.token}/server"
        links = []
        for address in netinfo.candidate_lan_ips():
            links.append({"label": address, "url": f"{scheme}://{address}:{lobby_port}{path}"})
        # Loopback: always correct for a player on this same machine.
        #
        # Spelled 127.0.0.1, NOT localhost: on a host whose /etc/hosts maps
        # localhost to ::1 first (common on Debian-family systems), a client
        # that prefers IPv6 is refused, because the lobby listens on IPv4 only.
        # A literal address cannot be resolved to the wrong family.
        links.append({"label": "this machine", "url": f"{scheme}://127.0.0.1:{lobby_port}{path}"})
        return links

    def public(self):
        """Return the JSON-safe summary handed to the control plane's API."""
        return {
            "token": self.token,
            "port": self.port,
            "created_at": self.created_at,
            "last_active": self.last_active,
            "age": round(time.time() - self.created_at, 1),
            "idle": round(time.time() - self.last_active, 1),
        }


# -- Supervisor ----------------------------------------------------------------
class InstanceManager:
    """Owns the set of live instances: allocates them, reaps them, routes to them.

    Thread-safe: allocation and reaping both take ``_lock``, and allocation also
    serialises on ``_spawn_lock`` so two simultaneous clicks cannot race for the
    same port.
    """

    def __init__(self, host="127.0.0.1", port_start=8001, max_instances=0,
                 idle_timeout=1800):
        """
        :param host: Loopback address instances bind (never the public one)
        :param port_start: First port instances may use
        :param max_instances: Hard cap on concurrent instances; 0 means no cap
        :param idle_timeout: Seconds of inactivity after which an instance is
            killed and its resources reclaimed. 0 disables reaping.
        """
        self.host = host
        self.port_start = port_start
        self.max_instances = max_instances
        self.idle_timeout = idle_timeout
        self._instances = {}          # token -> Instance
        self._lock = threading.RLock()
        self._spawn_lock = threading.Lock()
        self._stopping = threading.Event()
        self._reaper = None

    # -- Lifecycle -------------------------------------------------------------
    def start_reaper(self):
        """Start the background thread that reaps dead and idle instances."""
        if self.idle_timeout and self._reaper is None:
            self._reaper = threading.Thread(target=self._reap_loop, daemon=True)
            self._reaper.start()

    def _reap_loop(self):
        """Periodically discard instances that are dead or have gone quiet."""
        while not self._stopping.wait(15):
            try:
                self.reap()
            except Exception as e:
                print(f"\x1b[33m[instances] reaper error: {e}\x1b[0m")

    def reap(self):
        """Kill and forget every dead or idle instance.

        An instance is reaped when its child process has exited (a crash, or the
        player's browser closing it), or when nobody has touched it for
        ``idle_timeout``. Both cases free the port and the process immediately;
        a player who returns to a reaped link is told the session ended rather
        than left waiting.
        """
        now = time.time()
        with self._lock:
            doomed = []
            for inst in self._instances.values():
                if not inst.alive():
                    doomed.append((inst, "exited"))
                elif self.idle_timeout and (now - inst.last_active) > self.idle_timeout:
                    doomed.append((inst, "idle"))
            for inst, why in doomed:
                self._instances.pop(inst.token, None)
                if inst.alive():
                    self._kill(inst.pid)
                print(f"\x1b[33m[instances] reclaimed {inst.token} ({why})"
                      f" — {self._active_summary()}\x1b[0m")

    def stop_all(self):
        """Kill every instance. Called on launcher shutdown."""
        self._stopping.set()
        with self._lock:
            pids = [(i.token, i.pid) for i in self._instances.values()]
            self._instances.clear()
        for token, pid in pids:
            self._kill(pid)
        if pids:
            print(f"\x1b[33m[instances] stopped {len(pids)} game"
                  f"{'' if len(pids) == 1 else 's'}; {self._active_summary()}\x1b[0m")

    @staticmethod
    def _kill(pid):
        """Terminate a child, escalating to SIGKILL. Best-effort."""
        try:
            os.kill(pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            return
        for _ in range(20):
            try:
                done, _ = os.waitpid(pid, os.WNOHANG)
                if done:
                    return
            except ChildProcessError:
                return
            time.sleep(0.05)
        try:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
        except (ProcessLookupError, ChildProcessError, PermissionError):
            pass

    # -- Allocation ------------------------------------------------------------
    def count(self):
        """Return the number of live instances."""
        with self._lock:
            return len(self._instances)

    def at_capacity(self):
        """Return True when another instance would exceed the configured cap."""
        return self.max_instances > 0 and self.count() >= self.max_instances

    def _active_summary(self):
        """Describe how many games are active, for the console log.

        With no launcher page and no session list, this line is the operator's
        only view of the fleet, so it appears on every start and every death.

        :return: e.g. "1 game active (max 4)"
        """
        active = self.count()
        noun = "game" if active == 1 else "games"
        cap = f" (max {self.max_instances})" if self.max_instances else ""
        return f"{active} {noun} active{cap}"

    def allocate(self):
        """Fork a new game instance and return it.

        :return: The new Instance
        :raises CapacityError: if ``max_instances`` is reached
        :raises RuntimeError: if the fork or the port search fails
        """
        # Serialise spawning so two clicks cannot pick the same port.
        with self._spawn_lock:
            with self._lock:
                if self.at_capacity():
                    raise CapacityError(self.max_instances)
                taken = {i.port for i in self._instances.values()}
            port = find_free_port(self.host, self.port_start, taken)
            token = _new_token()
            while token in self._instances:
                token = _new_token()

            pid = self._fork_instance(token, port)
            inst = Instance(token, pid, port)
            with self._lock:
                self._instances[token] = inst
            print(f"\x1b[32m[instances] started {token} on {self.host}:{port}"
                  f" (pid {pid}) — {self._active_summary()}\x1b[0m")
            return inst

    def wait_until_ready(self, inst, timeout=15.0):
        """Block until `inst` accepts connections, or the timeout expires.

        A fork returns before the child has loaded its mods and bound its
        listener. With no launcher page the player is redirected straight into
        the game, so without this wait that redirect lands on a refusing port
        and shows a 502 for a game that is seconds away from working.

        :param inst: The instance returned by allocate()
        :param timeout: Seconds to wait before giving up
        :return: True if the instance is accepting connections
        """
        return wait_for_port(self.host, inst.port, timeout=timeout)

    def _fork_instance(self, token, port):
        """Fork a child that runs one server, and return its pid.

        The child never returns from this function: it either blocks serving or
        exits. Only the child is allowed to print, so each instance's log lines
        are attributable via ``core.serve``'s prefix.

        :param token: Instance token, used as the log prefix
        :param port: Port the child must bind
        :return: Child pid
        :raises RuntimeError: if fork is unavailable or fails
        """
        if not hasattr(os, "fork"):
            raise RuntimeError(
                "This platform cannot fork, so per-player game instances are unavailable. "
                "Use launch_server.py for a dedicated server instead."
            )
        pid = os.fork()
        if pid != 0:
            return pid
        # -- Child -------------------------------------------------------------
        # Everything below runs in the new process. A trap hands interrupts to
        # the parent, which owns the terminal, so Ctrl+C in a terminal never
        # kills a single instance out of a fleet and strands its player.
        try:
            signal.signal(signal.SIGINT, signal.SIG_IGN)
            # Tell the asset server the URL prefix its page is served under, so
            # the injected __PROTEAN_BASE matches the route the router uses.
            os.environ["PROTEAN_URL_BASE"] = f"/lane/{token}"
            from server import core
            core.serve(port, host=self.host, chunk_prefix=token)
        except BaseException:
            import traceback
            traceback.print_exc()
        finally:
            os._exit(0)

    # -- Lookup ----------------------------------------------------------------
    def peek(self, token):
        """Return the live Instance for `token` without marking it active.

        Use this for status queries. ``get()`` marks the instance active, so
        polling whether a game is live through ``get()`` would keep that game
        alive forever and the idle reaper could never do its job.

        :param token: Instance token
        """
        with self._lock:
            inst = self._instances.get(token)
        if inst is not None and inst.alive():
            return inst
        return None

    def get(self, token):
        """Return the live Instance for `token`, marking it active.

        This is the lookup for *player traffic*: a routed page, script or game
        socket. A game with none of those for long enough is reaped.

        :param token: Instance token
        """
        inst = self.peek(token)
        if inst is not None:
            inst.touch()
        return inst

    def list_live(self):
        """Return a snapshot of live instances, newest last."""
        with self._lock:
            return [i.public() for i in self._instances.values() if i.alive()]


class CapacityError(Exception):
    """Raised when the instance limit is reached.

    Carries the configured limit so the HTTP layer can say what the limit was
    instead of a bare failure.
    """

    def __init__(self, limit):
        self.limit = limit
        super().__init__(f"all {limit} game slots are in use")


# -- Shared HTTP backend -------------------------------------------------------
def wait_for_port(host, port, timeout=15.0):
    """Block until `host:port` accepts TCP connections, or the timeout expires.

    The child needs a moment to load mods and bind. A routed request that
    arrives before that would show the player a connection error for a server
    that is in fact coming up, so the control plane can use this to wait.

    :param host: Address to poll
    :param port: Port to poll
    :param timeout: Seconds to wait before giving up
    :return: True if the port became reachable
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.25)
            try:
                s.connect((host, port))
                return True
            except OSError:
                time.sleep(0.05)
    return False
