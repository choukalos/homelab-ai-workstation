# Quality Test: Tool Calling
## Prompt
What is the weather in San Francisco right now?

## Output

{
  "role": "assistant",
  "content": "",
  "reasoning_content": "The user wants the current weather in San Francisco. I have a get_weather tool. Parameters: city \"San Francisco\". Units not specified; default is fine, but I can specify celsius or fahrenheit. I'll just call with city.",
  "tool_calls": [
    {
      "type": "function",
      "function": {
        "name": "get_weather",
        "arguments": "{\"city\":\"San Francisco\"}"
      },
      "id": "cgLDkIQ1g9jSggEDK3BXoSO5MyUtiNJU"
    }
  ]
}
