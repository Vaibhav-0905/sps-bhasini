<USER_REQUEST>
Pasted markdown(20261001-072257).md
File
Working With Voice Streaming
Types of Streams
Unidirectional: Audio flows from VI → WebSocket Endpoint.
Bidirectional: Audio flows both ways (VI ↔ WebSocket Endpoint).
Unidirectional Streams
Direction: One-way (VI → WebSocket Endpoint)
Purpose: Stream call audio live to your endpoint for real-time processing.
Use cases: Live speech-to-text transcription
Real-time monitoring of agent calls
Supervisor coaching during calls
Note: Only the caller’s audio is streamed.
Bidirectional Streams
Direction: Two-way (VI ↔ WebSocket Endpoint)
Purpose: VI sends the caller’s audio to your endpoint.
Your endpoint sends audio responses back, which VI plays to the caller.
Use cases: Interactive voice bots (AI-powered assistants)
Dynamic, conversational IVR systems
Note: Enables two-way real-time conversation
Chunk Size Requirements
Minimum size: 1.6 KB (~100 ms of audio)
Smaller chunks may cause jitter or broken audio.
Maximum size: 50 KB
Larger chunks may lead to timeouts/delays.
Must be a multiple of 160 bytes
Each packet = 10 ms of audio (160 bytes).
Configuring a Unidirectional Stream
Using Streaming Object
[Unidirectional streaming setup](https://cts.myvi.in:8443/Cpaas/assets/img/media/image1.png)
Streaming mode only supports Background.
Unidirectional streaming can be enabled by selecting streaming type “Unidirectional”. Streaming mode is set as Background. If Background selected, stream would be created, and the call flow would be moved to the next flow object.
Using API
Unidirectional streaming can start by triggering our standard API(s) for all types of calls like incoming, outgoing, patching and Click-to-Calls. Refer to API documentation for more details.
Configuring a Bidirectional Stream
[Bidirectional streaming setup](https://cts.myvi.in:8443/Cpaas/assets/img/media/image2.png)
Select streaming type "Bidirectional".
Streaming mode is always Foreground.
Stream ends if call or WebSocket disconnects, is stopped by client, or stream duration ends.
Patch
<truncated 84710 bytes>
nks helps ensure the clear event works as intended.
Example: If two audio messages (5s each) are queued, and you send clear at the 3rd second, only the second will be cleared if the first is already playing.
Exit
{
  "event": "exit",
  "room_id": "<room id>"
}

The Exit Message is used within WebSocket communications to request the termination of an active session. When this message is sent, the server will initiate the process to safely close the WebSocket stream associated with the provided room ID. This ensures that the session is ended in an orderly fashion and allows any subsequent IVR logic to proceed without interruption.
Media Format Reference
Field	Value	Description
encoding	raw	PCM16 audio format
sample_rate	8000	8kHz mono
bit_rate	128000	128 kbps
payload	base64	Encoded PCM audio chunk
chunk	Integer	Sequence index
timestamp	Milliseconds	Offset from stream start
Both inbound and outbound audio must use this format in bidirectional streaming.,,,,,,,,,,





,,,,,,abhi mujhe isme ibd bhi integrate karna hai wo bhi ache se jo working ho to pls pahle ache se karna mujhe jitna tumko informarmation dena tha de diya hai or haa obd ka already intigrated hai or wo working hai to uspe kaam karne ki jarurat nhi hai samjhe sirf idb ache se fix karna hai 
</USER_REQUEST>
<ADDITIONAL_METADATA>
The current local time is: 2026-10-01T14:22:51+05:30.

The user's current state is as follows:
Active Document: c:\Users\Gopal\Desktop\git_vi_voice-agent\sps-bhasini-gopal-VI\sarvam\realtime-voice\prd-pipecat\main.py (LANGUAGE_PYTHON)
Cursor is on line: 6194
Other open documents:
- c:\Users\Gopal\Desktop\git_vi_voice-agent\sps-bhasini-gopal-VI\sarvam\realtime-voice\prd-pipecat\main.py (LANGUAGE_PYTHON)
</ADDITIONAL_METADATA>
<USER_SETTINGS_CHANGE>
The user changed setting `Model Selection` from None to Gemini 3.8 Flash (Medium). No need to comment on this change if the user doesn't ask about it. If reporting what model you are, please use a human readable name instead of the exact string.
</USER_SETTINGS_CHANGE>