"""Ask gatey a question with the official OpenAI SDK, unchanged except for base_url."""

import argparse

from openai import OpenAI

parser = argparse.ArgumentParser()
parser.add_argument("question")
parser.add_argument("--model", default="gatey-echo")
parser.add_argument("--stream", action="store_true")
parser.add_argument("--url", default="http://localhost:4100/v1")
args = parser.parse_args()

client = OpenAI(base_url=args.url, api_key="unused")
messages = [{"role": "user", "content": args.question}]

if args.stream:
    for chunk in client.chat.completions.create(model=args.model, messages=messages, stream=True):
        if chunk.choices and chunk.choices[0].delta.content:
            print(chunk.choices[0].delta.content, end="", flush=True)
    print()
else:
    reply = client.chat.completions.create(model=args.model, messages=messages)
    print(reply.choices[0].message.content)
