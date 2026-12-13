"""Construct a provider client without coupling the coordinator to authentication."""

from .portal import PortalClient


def create_client(session, data, provider, **kwargs):
    if provider.family == "energytalk":
        from .energytalk import EnergyTalkClient

        return EnergyTalkClient(session, data, provider)
    if provider.family == "daesung":
        from .daesung import DaesungClient

        return DaesungClient(session, data, provider)
    if provider.family == "haeyang":
        from .haeyang import HaeyangClient

        return HaeyangClient(session, data, provider)
    if provider.family == "gasapp":
        from .gasapp import GasappClient

        return GasappClient(session, data, provider)
    if provider.family == "samchully":
        from .samchully import SamchullyClient

        return SamchullyClient(session, data, provider)
    # Busan can use an authenticated cookie jar with no stored password.
    password = data.get("password", "") if provider.id == "busan" else data["password"]
    return PortalClient(session, data["username"], password, provider, **kwargs)
