import ipaddress


def _parse_address(
    value: str | None,
) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    if not value:
        return None
    candidate = value.strip()
    if candidate.startswith("[") and "]" in candidate:
        candidate = candidate[1 : candidate.index("]")]
    elif candidate.count(":") == 1:
        candidate = candidate.split(":", 1)[0]
    try:
        return ipaddress.ip_address(candidate)
    except ValueError:
        return None


def _trusted_networks(
    configured: str,
) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for value in configured.split(","):
        candidate = value.strip()
        if candidate:
            networks.append(ipaddress.ip_network(candidate, strict=False))
    return tuple(networks)


def _is_trusted(
    address: ipaddress.IPv4Address | ipaddress.IPv6Address,
    networks: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...],
) -> bool:
    return any(address in network for network in networks)


def resolve_client_ip(
    *,
    peer_host: str | None,
    forwarded_for: str | None,
    trusted_proxy_cidrs: str,
) -> str:
    """只在直接 peer 可信时解析代理链，否则使用 socket peer。"""

    peer = _parse_address(peer_host)
    if peer is None:
        return "unknown"
    networks = _trusted_networks(trusted_proxy_cidrs)
    if not _is_trusted(peer, networks) or not forwarded_for:
        return str(peer)

    forwarded = [
        address
        for value in forwarded_for.split(",")
        if (address := _parse_address(value)) is not None
    ]
    for candidate in reversed(forwarded):
        if not _is_trusted(candidate, networks):
            return str(candidate)
    return str(forwarded[0]) if forwarded else str(peer)
