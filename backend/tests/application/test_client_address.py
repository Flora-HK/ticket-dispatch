from app.application.client_address import resolve_client_ip


def test_untrusted_peer_ignores_forwarded_for() -> None:
    resolved = resolve_client_ip(
        peer_host="192.0.2.10",
        forwarded_for="198.51.100.10",
        trusted_proxy_cidrs="127.0.0.1/32",
    )

    assert resolved == "192.0.2.10"


def test_trusted_peer_uses_rightmost_untrusted_forwarded_address() -> None:
    resolved = resolve_client_ip(
        peer_host="127.0.0.1",
        forwarded_for="10.0.0.1, 198.51.100.20",
        trusted_proxy_cidrs="127.0.0.1/32,10.0.0.0/8",
    )

    assert resolved == "198.51.100.20"


def test_fully_trusted_forward_chain_uses_leftmost_address() -> None:
    resolved = resolve_client_ip(
        peer_host="127.0.0.1",
        forwarded_for="10.0.0.1, 10.0.0.2",
        trusted_proxy_cidrs="127.0.0.1/32,10.0.0.0/8",
    )

    assert resolved == "10.0.0.1"


def test_invalid_forwarded_values_fall_back_to_peer() -> None:
    resolved = resolve_client_ip(
        peer_host="127.0.0.1",
        forwarded_for="not-an-ip, 999.999.999.999",
        trusted_proxy_cidrs="127.0.0.1/32",
    )

    assert resolved == "127.0.0.1"


def test_forwarded_addresses_accept_ports_and_ipv6_brackets() -> None:
    resolved = resolve_client_ip(
        peer_host="127.0.0.1:50000",
        forwarded_for="[2001:db8::1]:443, 198.51.100.30:8080",
        trusted_proxy_cidrs="127.0.0.1/32",
    )

    assert resolved == "198.51.100.30"


def test_unknown_peer_is_stable() -> None:
    resolved = resolve_client_ip(
        peer_host=None,
        forwarded_for="198.51.100.40",
        trusted_proxy_cidrs="127.0.0.1/32",
    )

    assert resolved == "unknown"
