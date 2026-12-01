"""
Host address discovery, shared by both launchers.

Both the headless server and the interactive launcher have to answer "what
address do I tell other players to use?". Keeping that in one place means the
two can never disagree about which interface counts as the LAN one.

The answer is inherently a guess: a machine can have several interfaces (Wi-Fi
and Ethernet, plus VPN tunnels and container bridges), and only the person
sitting in front of it knows which one the other players can reach. So this
module returns *candidates*, best-first, rather than a single authoritative IP,
and callers are expected to let a human pick when it matters.
"""
import socket, ipaddress


def _candidate_addresses():
    """Return this machine's non-loopback IPv4 addresses, most likely first.

    Two sources are combined because neither is sufficient alone:

    - the interface the OS would use to reach the internet (a UDP "connect"
      sends no packet but makes the kernel choose a route), and
    - every address the hostname resolves to, which catches machines with a
      public address but no default route.

    Loopback and link-local addresses are dropped: they are never the right
    thing to hand to another machine.

    :return: List of address strings, best candidate first
    """
    found = []

    # 1. The interface the kernel routes outbound traffic through. This is the
    #    right answer in the common single-NIC case.
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            # TEST-NET-1 address: no packet leaves the machine, but a route is
            # still selected, which is all we are asking for.
            probe.connect(("192.0.2.1", 1))
            found.append(probe.getsockname()[0])
        finally:
            probe.close()
    except OSError:
        pass

    # 2. Whatever the hostname resolves to.
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.append(info[4][0])
    except OSError:
        pass

    # Deduplicate while preserving order, and keep only plausible LAN addresses.
    ordered = []
    for address in found:
        if address in ordered:
            continue
        try:
            ip = ipaddress.IPv4Address(address)
        except ValueError:
            continue
        if ip.is_loopback or ip.is_link_local or ip.is_unspecified:
            continue
        ordered.append(address)
    return ordered


def find_lan_ip():
    """Return the most likely LAN address of this machine, or None.

    Kept for the callers that only want one address (a log line, a hint in the
    UI). Use :func:`candidate_lan_ips` when the address is going into a link
    someone else has to actually connect to.

    :return: An IPv4 address string, or None if nothing suitable was found
    """
    candidates = _candidate_addresses()
    return candidates[0] if candidates else None


def candidate_lan_ips():
    """Return every plausible LAN address of this machine, best first.

    A multi-homed machine (Wi-Fi + Ethernet, or a VPN adapter) has no single
    correct answer, so the UI offers all of them rather than guessing badly.

    :return: List of address strings (may be empty)
    """
    return _candidate_addresses()
