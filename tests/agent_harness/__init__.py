"""H01: reusable, bounded, synthetic agent harness for offline compatibility tests.

Test-only code. It drives the real gateway application through real client libraries
(OpenAI SDK, LangChain, LangGraph, plain HTTP) while every provider is a scripted fake
transport. It never executes model-generated code and never opens a network socket.
"""
