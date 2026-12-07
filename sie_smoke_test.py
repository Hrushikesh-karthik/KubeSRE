
import os
from dotenv import load_dotenv
from sie_sdk import SIEClient
from sie_sdk.types import Item

load_dotenv()

api_key = os.getenv("SIE_API_KEY")

if not api_key:
    raise ValueError("SIE_API_KEY not found in .env")

client = SIEClient(
    "https://api.superlinked.com",
    api_key=api_key
)

model = "Snowflake/snowflake-arctic-embed-l-v2.0"

text = """
Kubernetes incident:
Pod nginx is experiencing ImagePullBackOff.
The container image nginx:999999 could not be pulled.
The image tag does not exist.
"""

result = client.encode(
    model,
    [Item(text=text)]
)

embedding = result[0]["dense"]

print("SIE connection successful!")
print("Model:", model)
print("Embedding dimensions:", len(embedding))
print("First 5 values:", embedding[:5])
