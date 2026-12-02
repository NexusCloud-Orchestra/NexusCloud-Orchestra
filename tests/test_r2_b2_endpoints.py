"""R2 and B2 are the S3 adapter with another endpoint. Mocks only: no account, no network.

What a real R2 or B2 accepts is not checked here or anywhere in this repository.
"""
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from botocore.stub import Stubber

from app.services.client_cache import provider_clients
from app.services.providers import PROVIDER_CLASSES, B2Provider, R2Provider, S3Provider

CREDS = {"aws_access_key_id": "placeholder-key", "aws_secret_access_key": "placeholder-secret", "account_id": "0" * 32}
CASES = {
    "r2": (R2Provider, "auto", "0" * 32 + ".r2.cloudflarestorage.com"),
    "b2": (B2Provider, "us-west-004", "s3.us-west-004.backblazeb2.com"),
}


@pytest.fixture(autouse=True)
def _fresh_clients():
    provider_clients.clear()
    yield
    provider_clients.clear()


def connection(region):
    return SimpleNamespace(id=uuid.uuid4(), region=region, bucket_name="my-bucket")


@pytest.mark.parametrize("name", CASES)
def test_the_adapter_changes_nothing_but_the_endpoint(name):
    cls = CASES[name][0]
    assert PROVIDER_CLASSES[name] is cls and cls.__bases__ == (S3Provider,)
    # `validate` only checks the credential fields; every storage operation is inherited.
    assert {key for key in vars(cls) if not key.startswith("__") and key != "_abc_impl"} <= {"endpoint", "validate"}


@pytest.mark.parametrize("name", CASES)
async def test_signed_urls_point_at_the_provider_and_use_signature_v4(name):
    cls, region, host = CASES[name]
    adapter, where = cls(), connection(region)
    upload, headers = await adapter.upload_url(where, CREDS, "u/key", "text/plain", None)
    download = await adapter.download_url(where, CREDS, "u/key", None)
    assert headers == {"Content-Type": "text/plain"}
    for url, expires in ((upload, "900"), (download, "3600")):
        parts = urlsplit(url)
        query = parse_qs(parts.query)
        assert (parts.scheme, parts.netloc, parts.path) == ("https", host, "/my-bucket/u/key")
        assert query["X-Amz-Algorithm"] == ["AWS4-HMAC-SHA256"]
        assert query["X-Amz-Expires"] == [expires]
        # A checksum in a signed PUT would be that of an empty body, and break the browser upload.
        assert not [key for key in query if "checksum" in key.lower()]


@pytest.mark.parametrize("name", CASES)
async def test_head_list_and_delete_send_plain_s3_requests(name):
    cls, region, _ = CASES[name]
    adapter, where = cls(), connection(region)
    client = await adapter.client(where, CREDS)
    when = datetime(2030, 1, 1, tzinfo=timezone.utc)
    with Stubber(client) as stub:
        stub.add_response("head_bucket", {}, {"Bucket": "my-bucket"})
        stub.add_response("head_object", {"ContentLength": 3}, {"Bucket": "my-bucket", "Key": "u/a"})
        stub.add_client_error("head_object", http_status_code=404, expected_params={"Bucket": "my-bucket", "Key": "u/b"})
        stub.add_response("list_objects_v2", {"Contents": [{"Key": "u/a", "Size": 3, "LastModified": when}],
                          "IsTruncated": True, "NextContinuationToken": "next"}, {"Bucket": "my-bucket", "Prefix": "u/"})
        stub.add_response("list_objects_v2", {"IsTruncated": False},
                          {"Bucket": "my-bucket", "Prefix": "u/", "ContinuationToken": "next"})
        stub.add_response("delete_object", {}, {"Bucket": "my-bucket", "Key": "u/a"})
        await adapter.verify_connection(where, CREDS)
        assert await adapter.size(where, CREDS, "u/a", None) == 3
        assert await adapter.exists(where, CREDS, "u/b", None) is False
        assert [item.key for item in await adapter.list_objects(where, CREDS, "u/")] == ["u/a"]
        await adapter.delete(where, CREDS, "u/a", None)
        stub.assert_no_pending_responses()
