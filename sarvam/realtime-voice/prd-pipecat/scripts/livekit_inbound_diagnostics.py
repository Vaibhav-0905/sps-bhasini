from __future__ import annotations

import argparse
import asyncio
import json
import os
from typing import Any

from dotenv import load_dotenv
from google.protobuf.json_format import MessageToDict
from livekit import api as lk_api


def _require_env(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise SystemExit(f"Missing required environment variable: {name}")
    return value


def _to_dict(message: Any) -> dict[str, Any]:
    return MessageToDict(
        message,
        preserving_proto_field_name=True,
    )


def _compact(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _compact(item) for key, item in value.items() if item not in (None, "", [], {})}
    if isinstance(value, list):
        return [_compact(item) for item in value]
    return value


async def main() -> None:
    parser = argparse.ArgumentParser(description="Inspect LiveKit inbound SIP state without printing secrets.")
    parser.add_argument("--room", help="Optional room name to inspect participants for.")
    args = parser.parse_args()

    load_dotenv(override=True)
    livekit_url = _require_env("LIVEKIT_URL")
    livekit_api_key = _require_env("LIVEKIT_API_KEY")
    livekit_api_secret = _require_env("LIVEKIT_API_SECRET")

    lk = lk_api.LiveKitAPI(
        url=livekit_url,
        api_key=livekit_api_key,
        api_secret=livekit_api_secret,
    )
    try:
        inbound_trunks = await lk.sip.list_sip_inbound_trunk(lk_api.ListSIPInboundTrunkRequest())
        dispatch_rules = await lk.sip.list_sip_dispatch_rule(lk_api.ListSIPDispatchRuleRequest())
        rooms = await lk.room.list_rooms(lk_api.ListRoomsRequest())

        report: dict[str, Any] = {
            "livekit_url": livekit_url,
            "inbound_trunks": _to_dict(inbound_trunks),
            "dispatch_rules": _to_dict(dispatch_rules),
            "rooms": _to_dict(rooms),
        }

        room_names: list[str] = []
        if args.room:
            room_names.append(args.room)
        else:
            for room in getattr(rooms, "rooms", []):
                name = getattr(room, "name", "")
                if name:
                    room_names.append(name)

        participants: dict[str, Any] = {}
        for room_name in room_names:
            try:
                participants[room_name] = _to_dict(
                    await lk.room.list_participants(lk_api.ListParticipantsRequest(room=room_name))
                )
            except Exception as exc:
                participants[room_name] = {"error": str(exc)}
        if participants:
            report["participants"] = participants

        print(json.dumps(_compact(report), indent=2, ensure_ascii=False))
    finally:
        await lk.aclose()


if __name__ == "__main__":
    asyncio.run(main())
