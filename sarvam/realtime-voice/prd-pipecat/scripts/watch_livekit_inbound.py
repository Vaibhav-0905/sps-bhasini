from __future__ import annotations

import argparse
import asyncio
import os
import time
from typing import Any

from dotenv import load_dotenv
from livekit import api as lk_api


def _require_env(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise SystemExit(f"Missing required environment variable: {name}")
    return value


def _participant_summary(participant: Any) -> str:
    identity = getattr(participant, "identity", "") or "unknown"
    kind = getattr(participant, "kind", "") or "unknown"
    state = getattr(participant, "state", "") or "unknown"
    attributes = getattr(participant, "attributes", None) or {}
    sip_call_id = attributes.get("sip.callID") or attributes.get("sip.call_id") or ""
    sip_from = attributes.get("sip.phoneNumber") or attributes.get("sip.from") or ""
    sip_to = attributes.get("sip.trunkPhoneNumber") or attributes.get("sip.to") or ""
    details = [f"identity={identity}", f"kind={kind}", f"state={state}"]
    if sip_from:
        details.append(f"from={sip_from}")
    if sip_to:
        details.append(f"to={sip_to}")
    if sip_call_id:
        details.append(f"sip_call_id={sip_call_id}")
    return " ".join(details)


async def main() -> None:
    parser = argparse.ArgumentParser(description="Poll LiveKit rooms/participants while placing an inbound SIP call.")
    parser.add_argument("--seconds", type=int, default=120, help="How long to watch for inbound activity.")
    parser.add_argument("--interval", type=float, default=2.0, help="Polling interval in seconds.")
    parser.add_argument("--prefix", default="call-", help="Room name prefix to highlight.")
    args = parser.parse_args()

    load_dotenv(override=True)
    lk = lk_api.LiveKitAPI(
        url=_require_env("LIVEKIT_URL"),
        api_key=_require_env("LIVEKIT_API_KEY"),
        api_secret=_require_env("LIVEKIT_API_SECRET"),
    )
    seen: set[str] = set()
    started_at = time.monotonic()
    print(f"Watching LiveKit inbound rooms for {args.seconds}s. Call the DID now.")
    try:
        while time.monotonic() - started_at < args.seconds:
            rooms = await lk.room.list_rooms(lk_api.ListRoomsRequest())
            active_names = [getattr(room, "name", "") for room in getattr(rooms, "rooms", []) if getattr(room, "name", "")]
            highlighted = [name for name in active_names if name.startswith(args.prefix)]
            names_to_check = highlighted or active_names

            for room_name in names_to_check:
                participants = await lk.room.list_participants(lk_api.ListParticipantsRequest(room=room_name))
                participant_lines = [
                    _participant_summary(participant)
                    for participant in getattr(participants, "participants", [])
                ]
                fingerprint = f"{room_name}|{'|'.join(participant_lines)}"
                if fingerprint not in seen:
                    seen.add(fingerprint)
                    elapsed = time.monotonic() - started_at
                    print(f"[{elapsed:6.1f}s] room={room_name}")
                    if participant_lines:
                        for line in participant_lines:
                            print(f"          participant {line}")
                    else:
                        print("          no participants yet")

            await asyncio.sleep(args.interval)
    finally:
        await lk.aclose()


if __name__ == "__main__":
    asyncio.run(main())
