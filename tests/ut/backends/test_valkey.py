import asyncio
import pickle
from unittest.mock import AsyncMock, create_autospec, patch

import pytest
from glide import Batch, ConditionalChange, ExpirySet, ExpiryType, GlideClient
from glide import RequestError

from aiocache.backends.valkey import ValkeyCache
from aiocache.base import BaseCache
from aiocache.serializers import JsonSerializer, PickleSerializer
from ...utils import Keys, ensure_key


@pytest.fixture
async def valkey(valkey_config):
    async with ValkeyCache(config=valkey_config) as valkey:
        with patch.object(valkey, "client", autospec=True) as m:
            # These methods actually return an awaitable.
            for method in (
                "eval",
                "expire",
                "get",
                "execute_command",
                "exists",
                "incrby",
                "persist",
                "delete",
                "scan",
                "flushdb",
            ):
                setattr(m, method, AsyncMock(return_value=None, spec_set=()))
            m.mget = AsyncMock(return_value=[None], spec_set=())
            m.set = AsyncMock(return_value="OK", spec_set=())
            yield valkey


class TestValkeyCache:
    @pytest.fixture
    def set_test_namespace(self, valkey_cache):
        valkey_cache.namespace = "test"
        yield
        valkey_cache.namespace = None

    async def test_get(self, valkey):
        valkey.client.get.return_value = b"value"
        assert await valkey._get(Keys.KEY) == "value"
        valkey.client.get.assert_called_with(Keys.KEY)

    async def test_gets(self, valkey):
        await valkey._gets(Keys.KEY)
        valkey.client.get.assert_called_with(Keys.KEY)

    async def test_set(self, valkey):
        await valkey._set(Keys.KEY, "value")
        valkey.client.set.assert_called_with(Keys.KEY, "value", expiry=None)

        await valkey._set(Keys.KEY, "value", ttl=1)
        valkey.client.set.assert_called_with(
            Keys.KEY, "value", expiry=ExpirySet(ExpiryType.SEC, 1)
        )

    async def test_set_cas_token(self, mocker, valkey):
        mocker.patch.object(valkey, "_cas")
        await valkey._set(
            Keys.KEY, "value", _cas_token="old_value", _conn=valkey.client
        )
        valkey._cas.assert_called_with(
            Keys.KEY, "value", "old_value", ttl=None, _conn=valkey.client
        )

    async def test_set_cas_token_ttl(self, mocker, valkey):
        mocker.patch.object(valkey, "_cas")
        await valkey._set(
            Keys.KEY, "value", ttl=1, _cas_token="old_value", _conn=valkey.client
        )
        valkey._cas.assert_called_with(
            Keys.KEY,
            "value",
            "old_value",
            ttl=ExpirySet(ExpiryType.SEC, 1),
            _conn=valkey.client,
        )

    async def test_set_cas_token_float_ttl(self, mocker, valkey):
        mocker.patch.object(valkey, "_cas")
        await valkey._set(
            Keys.KEY, "value", ttl=1.1, _cas_token="old_value", _conn=valkey.client
        )
        valkey._cas.assert_called_with(
            Keys.KEY,
            "value",
            "old_value",
            ttl=ExpirySet(ExpiryType.MILLSEC, 1100),
            _conn=valkey.client,
        )

    async def test_cas(self, mocker, valkey):
        mocker.spy(valkey, "_get")
        mocker.spy(valkey, "_cas")
        await valkey._cas(Keys.KEY, "value", "old_value", ttl=10, _conn=valkey.client)
        valkey._get.assert_called_with(Keys.KEY)
        assert valkey._cas.spy_return == 0

    async def test_cas_float_ttl(self, mocker, valkey):
        spy = mocker.spy(valkey, "_get")
        await valkey._cas(Keys.KEY, "value", "old_value", ttl=0.1, _conn=valkey.client)
        spy.assert_called_with(Keys.KEY)
        mocker.stop(spy)
        mock = mocker.patch.object(valkey, "_get", return_value="old_value")
        await valkey._cas(Keys.KEY, "value", "old_value", ttl=0.1, _conn=valkey.client)
        mock.assert_called_once()
        valkey.client.set.assert_called_with(Keys.KEY, "value", expiry=0.1)

    async def test_multi_get(self, valkey):
        await valkey._multi_get([Keys.KEY, Keys.KEY_1])
        valkey.client.mget.assert_called_with([Keys.KEY, Keys.KEY_1])

    async def test_multi_set(self, valkey):
        await valkey._multi_set([(Keys.KEY, "value"), (Keys.KEY_1, "random")])
        valkey.client.mset.assert_called_with({Keys.KEY: "value", Keys.KEY_1: "random"})

    async def test_multi_set_with_ttl(self, valkey, mocker):
        mock_mset = mocker.patch.object(Batch, "mset")
        mock_expire = mocker.patch.object(Batch, "expire")
        await valkey._multi_set([(Keys.KEY, "value"), (Keys.KEY_1, "random")], ttl=1)

        valkey.client.exec.assert_called()

        assert mock_mset.call_count == 1
        assert mock_expire.call_count == 2
        mock_expire.assert_any_call(Keys.KEY, 1)
        mock_expire.assert_any_call(Keys.KEY_1, 1)

    async def test_add(self, valkey):
        await valkey._add(Keys.KEY, "value")
        valkey.client.set.assert_called_with(
            Keys.KEY, "value", conditional_set=ConditionalChange.ONLY_IF_DOES_NOT_EXIST
        )

        await valkey._add(Keys.KEY, "value", 1)
        valkey.client.set.assert_called_with(
            Keys.KEY,
            "value",
            conditional_set=ConditionalChange.ONLY_IF_DOES_NOT_EXIST,
            expiry=ExpirySet(ExpiryType.SEC, 1),
        )

    async def test_add_existing(self, valkey):
        valkey.client.set.return_value = False
        with pytest.raises(ValueError):
            await valkey._add(Keys.KEY, "value")

    async def test_add_float_ttl(self, valkey):
        await valkey._add(Keys.KEY, "value", 0.1)
        assert valkey.client.set.call_args.args[0] == Keys.KEY
        assert (
            valkey.client.set.call_args.kwargs["conditional_set"]
            == ConditionalChange.ONLY_IF_DOES_NOT_EXIST
        )
        assert (
            valkey.client.set.call_args.kwargs["expiry"].get_cmd_args()
            == ExpirySet(ExpiryType.MILLSEC, 100).get_cmd_args()
        )

    async def test_exists(self, valkey):
        valkey.client.exists.return_value = 1
        await valkey._exists(Keys.KEY)
        valkey.client.exists.assert_called_with([Keys.KEY])

    async def test_increment(self, valkey):
        await valkey._increment(Keys.KEY, delta=2)
        valkey.client.incrby.assert_called_with(Keys.KEY, 2)

    async def test_increment_typerror(self, valkey):
        valkey.client.incrby.side_effect = RequestError("msg")
        with pytest.raises(TypeError):
            await valkey._increment(Keys.KEY, delta=2)
        valkey.client.incrby.assert_called_with(Keys.KEY, 2)

    async def test_expire(self, valkey):
        await valkey._expire(Keys.KEY, 1)
        valkey.client.expire.assert_called_with(Keys.KEY, 1)
        await valkey._increment(Keys.KEY, 2)

    async def test_expire_0_ttl(self, valkey):
        await valkey._expire(Keys.KEY, ttl=0)
        valkey.client.persist.assert_called_with(Keys.KEY)

    async def test_delete(self, valkey):
        await valkey._delete(Keys.KEY)
        valkey.client.delete.assert_called_with([Keys.KEY])

    async def test_clear(self, valkey):
        valkey.client.scan.return_value = [b"0", ["nm:a", "nm:b"]]
        await valkey._clear("nm")
        valkey.client.delete.assert_called_with(["nm:a", "nm:b"])

    async def test_clear_no_keys(self, valkey):
        valkey.client.scan.return_value = [b"0", []]
        await valkey._clear("nm")
        valkey.client.delete.assert_not_called()

    async def test_clear_no_namespace(self, valkey):
        await valkey._clear()
        assert valkey.client.flushdb.call_count == 1

    async def test_redlock_release(self, mocker, valkey):
        mocker.patch.object(valkey, "_get", return_value="random")
        await valkey._redlock_release(Keys.KEY, "random")
        valkey._get.assert_called_once_with(Keys.KEY)
        valkey.client.delete.assert_called_once_with([Keys.KEY])

    def test_name(self):
        assert ValkeyCache.NAME == "valkey"

    def test_inheritance(self, valkey_config):
        assert isinstance(ValkeyCache(config=valkey_config), BaseCache)

    def test_default_serializer(self, valkey_config):
        assert isinstance(ValkeyCache(config=valkey_config).serializer, JsonSerializer)

    @pytest.mark.parametrize(
        "path,expected",
        (("", {}), ("/", {}), ("/1", {"db": "1"}), ("/1/2/3", {"db": "1"})),
    )
    def test_parse_uri_path(self, path, expected, valkey_config):
        assert ValkeyCache(config=valkey_config).parse_uri_path(path) == expected

    @pytest.mark.parametrize(
        "namespace, expected",
        (
            (None, "test:" + ensure_key(Keys.KEY)),
            ("", ensure_key(Keys.KEY)),
            ("my_ns", "my_ns:" + ensure_key(Keys.KEY)),
        ),
    )
    def test_build_key_double_dot(
        self, set_test_namespace, valkey_cache, namespace, expected
    ):
        assert valkey_cache.build_key(Keys.KEY, namespace) == expected

    def test_build_key_no_namespace(self, valkey_cache):
        assert valkey_cache.build_key(Keys.KEY, namespace=None) == Keys.KEY

    async def test_custom_serializer(self, valkey_config):
        value = {"one": {"nested": "1"}, "two": 2}
        serialized = pickle.dumps(value)

        async with ValkeyCache(config=valkey_config, serializer=PickleSerializer()) as vc:
            assert isinstance(vc.serializer, PickleSerializer)
            await vc.set(Keys.KEY, value)
            assert await vc.get(Keys.KEY) == pickle.loads(serialized)

    async def test_default_key_builder(self, valkey_config):
        # use .value in this test. see: https://github.com/python/cpython/issues/100458
        async with ValkeyCache(config=valkey_config) as default:
            await default.set(Keys.KEY.value, "value", namespace="namespace")
            assert await default.client.exists(["namespace:key"])

    async def test_custom_key_builder(self, valkey_config):
        async with ValkeyCache(
            config=valkey_config, key_builder=lambda k, ns: f"{ns}__{k}" if ns else k
        ) as vc:
            await vc.set(Keys.KEY.value, "value", namespace="namespace")
            assert await vc.get(Keys.KEY.value, namespace="namespace") == "value"
            assert await vc.client.exists(["namespace__key"])

    async def test_raw(self, valkey_config):
        async with ValkeyCache(config=valkey_config) as cache:
            set_v = await cache.raw("set", Keys.KEY, "Any")
            get_v = await cache.raw("get", Keys.KEY)
        assert set_v == "OK"
        assert get_v == "Any"

    async def test_aenter_reentrant_raises(self, valkey_config):
        client = create_autospec(GlideClient, spec_set=True, instance=True)
        with patch(
            "aiocache.backends.valkey.GlideClient.create",
            autospec=True,
            spec_set=True,
            return_value=client,
        ) as mock_create:
            cache = ValkeyCache(config=valkey_config)
            async with cache:
                with pytest.raises(RuntimeError):
                    async with cache:
                        pass  # pragma: no cover
            mock_create.assert_awaited_once_with(valkey_config)
            client.close.assert_awaited_once()
            assert cache.client is None

    async def test_aenter_concurrent_raises(self, valkey_config):
        client = create_autospec(GlideClient, spec_set=True, instance=True)
        creating = asyncio.Event()
        release = asyncio.Event()

        async def slow_create(_config):
            if not creating.is_set():  # pragma: no branch
                creating.set()
                await release.wait()
            return client

        with patch(
            "aiocache.backends.valkey.GlideClient.create",
            autospec=True,
            spec_set=True,
            side_effect=slow_create,
        ) as mock_create:
            cache = ValkeyCache(config=valkey_config)

            async def enter_first():
                async with cache:
                    assert cache.client is client

            first_task = asyncio.create_task(enter_first())
            await creating.wait()

            try:
                with pytest.raises(RuntimeError):
                    async with cache:
                        pass  # pragma: no cover
            finally:
                release.set()
                await first_task

            mock_create.assert_awaited_once_with(valkey_config)
            client.close.assert_awaited_once()
            assert cache.client is None

    async def test_aenter_after_aexit_reconnects(self, valkey_config):
        first = create_autospec(GlideClient, spec_set=True, instance=True)
        second = create_autospec(GlideClient, spec_set=True, instance=True)
        with patch(
            "aiocache.backends.valkey.GlideClient.create",
            autospec=True,
            spec_set=True,
            side_effect=[first, second],
        ):
            cache = ValkeyCache(config=valkey_config)
            assert repr(cache) == "ValkeyCache (localhost:6379)"

            async with cache:
                assert cache.client is first
                assert repr(cache) == "ValkeyCache (localhost:6379)"
            assert cache.client is None
            assert repr(cache) == "ValkeyCache (localhost:6379)"

            async with cache:
                assert cache.client is second
            assert cache.client is None
            first.close.assert_awaited_once()
            second.close.assert_awaited_once()

    @pytest.mark.parametrize(
        "exc",
        (RuntimeError("close failed"), asyncio.CancelledError()),
    )
    async def test_aexit_close_failure_clears_client(self, valkey_config, exc):
        first = create_autospec(GlideClient, spec_set=True, instance=True)
        first.close.side_effect = exc
        second = create_autospec(GlideClient, spec_set=True, instance=True)
        with patch(
            "aiocache.backends.valkey.GlideClient.create",
            autospec=True,
            spec_set=True,
            side_effect=[first, second],
        ):
            cache = ValkeyCache(config=valkey_config)
            with pytest.raises(type(exc)):
                async with cache:
                    assert cache.client is first
            assert cache.client is None
            first.close.assert_awaited_once()

            async with cache:
                assert cache.client is second
            assert cache.client is None
            second.close.assert_awaited_once()
