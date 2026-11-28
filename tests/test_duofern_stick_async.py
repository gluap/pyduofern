# coding=utf-8
#   python interface for dufoern usb stick
#   Copyright (C) 2017 Paul Görgen
#   Rough python re-write of the FHEM duofern modules by telekatz, also licensed under GPLv2
#   This re-write contains only negligible amounts of original code
#   apart from some comments to facilitate translation of the not-yet
#   translated parts of the original software. Modification dates are
#   documented as submits to the git repository of this code, currently
#   maintained at https://github.com/gluap/pyduofern.git

#   This program is free software; you can redistribute it and/or modify
#   it under the terms of the GNU General Public License as published by
#   the Free Software Foundation; either version 2 of the License, or
#   (at your option) any later version.

#   This program is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty of
#   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#   GNU General Public License for more details.

#   You should have received a copy of the GNU General Public License
#   along with this program; if not, write to the Free Software Foundation,
#   Inc., 51 Franklin Street, Fifth Floor, Boston, MA 02110-1301  USA

import asyncio
import datetime
import logging
import os
import tempfile

import pytest

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

from pyduofern import DuofernStickAsync, DuofernException, duoACK  # import DuofernStickAsync
from pyduofern import duofern_stick


# from pyduofern.duofern_stick import DuofernStickAsync


@pytest.fixture(
    params=[os.path.join(os.path.abspath(os.path.dirname(__file__)), 'files', 'duofern.json'),
            os.path.join(os.path.abspath(os.path.dirname(__file__)), 'files', 'duofern_recording.json'),
            tempfile.mktemp()])
def configfile(request):
    return request.param


class TransportMock:
    def __init__(self, proto):
        super(TransportMock).__init__()
        self.proto = proto
        self.unittesting = True

    def write(self, data):
        logger.warning("writing {} detected by mock writer".format(data))
        if data != bytearray.fromhex(duoACK):
            self.proto.data_received(bytearray.fromhex(duoACK))
        self.proto._ready.set()


class AsyncTransportMock:
    def __init__(self):
        self.allow_setup = asyncio.Event()
        self.setup_started = asyncio.Event()
        self.error = None
        self.pin_settings = None
        self.writes = []
        self.closed = False

    async def set_modem_pins(self, **kwargs):
        self.pin_settings = kwargs
        self.setup_started.set()
        await self.allow_setup.wait()
        if self.error:
            raise self.error

    def write(self, data):
        self.writes.append(data)

    def close(self):
        self.closed = True


class ReplyingTransportMock(AsyncTransportMock):
    def __init__(self, proto):
        super().__init__()
        self.proto = proto

    def write(self, data):
        super().write(data)
        if data != bytearray.fromhex(duoACK):
            self.proto.data_received(bytearray.fromhex(duoACK))


@pytest.mark.asyncio
async def test_connection_waits_for_rts_before_writing(event_loop):
    proto = DuofernStickAsync(event_loop, system_code="ffff", config_file_json=tempfile.mktemp())
    transport = AsyncTransportMock()
    proto.send(duoACK)
    proto.connection_made(transport)
    await transport.setup_started.wait()
    await asyncio.sleep(0.1)
    assert transport.pin_settings == {"rts": False}
    assert not proto._ready.is_set()
    assert transport.writes == []

    transport.allow_setup.set()
    await asyncio.wait_for(proto._ready.wait(), 1)
    await asyncio.sleep(0.1)
    assert transport.writes == [bytearray.fromhex(duoACK)]
    proto.connection_lost(None)
    await asyncio.gather(proto.send_loop, return_exceptions=True)


@pytest.mark.asyncio
async def test_connection_closes_if_rts_setup_fails(event_loop, caplog):
    proto = DuofernStickAsync(event_loop, system_code="ffff", config_file_json=tempfile.mktemp())
    transport = AsyncTransportMock()
    transport.error = OSError("RTS setup failed")
    transport.allow_setup.set()
    proto.send(duoACK)
    proto.connection_made(transport)
    await transport.setup_started.wait()
    await asyncio.sleep(0)
    assert transport.closed
    assert not proto._ready.is_set()
    assert transport.writes == []
    assert "RTS setup failed" in caplog.text
    await asyncio.gather(proto.send_loop, return_exceptions=True)


@pytest.mark.asyncio
async def test_connection_loss_cancels_pending_rts_setup(event_loop):
    proto = DuofernStickAsync(event_loop, system_code="ffff", config_file_json=tempfile.mktemp())
    transport = AsyncTransportMock()
    proto.connection_made(transport)
    await transport.setup_started.wait()
    proto.connection_lost(None)
    await asyncio.sleep(0)
    assert not proto._ready.is_set()
    assert proto.send_loop.done()


@pytest.mark.asyncio
async def test_command_hook_queues_synchronously(event_loop):
    proto = DuofernStickAsync(event_loop, system_code="ffff", config_file_json=tempfile.mktemp())
    transport = AsyncTransportMock()
    proto.transport = transport
    proto._ready.set()
    message = "0D" + "00" * 17 + "zzzzzz" + "00"

    result = proto.duofern_parser.send(message)

    assert result is None
    await asyncio.sleep(0.1)
    assert transport.writes == [bytearray.fromhex(message.replace("zzzzzz", "6fffff"))]
    proto.connection_lost(None)
    await asyncio.gather(proto.send_loop, return_exceptions=True)


@pytest.mark.asyncio
async def test_async_sender_tracks_acknowledgements_and_retries(event_loop):
    proto = DuofernStickAsync(event_loop, system_code="ffff", config_file_json=tempfile.mktemp())
    transport = AsyncTransportMock()
    proto.transport = transport
    proto._ready.set()
    message = "0D" + "00" * 14 + "a1b2c3d4e5f6" + "00"
    key = message[-14:-2]

    proto.send(message)
    await asyncio.sleep(0.1)
    assert len(transport.writes) == 1
    assert key in proto.unacknowledged

    proto.process_message("81" + "00" * 14 + "a1b2c3d4e5f6" + "00")
    assert key not in proto.unacknowledged

    proto.send(message)
    await asyncio.sleep(0.1)
    proto.unacknowledged[key].next = datetime.datetime.now() - datetime.timedelta(seconds=1)
    proto.unacknowledged[key].retries = 1
    proto._handle_resends()
    assert proto.unacknowledged[key].retries == 0
    await asyncio.sleep(0.1)
    assert len(transport.writes) == 3

    proto.unacknowledged[key].next = datetime.datetime.now() - datetime.timedelta(seconds=1)
    proto._handle_resends()
    assert key not in proto.unacknowledged
    proto.connection_lost(None)
    await asyncio.gather(proto.send_loop, return_exceptions=True)


@pytest.mark.asyncio
async def test_async_maintenance_requests_periodic_status(event_loop):
    proto = DuofernStickAsync(event_loop, system_code="ffff", config_file_json=tempfile.mktemp())
    transport = AsyncTransportMock()
    proto.transport = transport
    proto._ready.set()
    proto.updating_interval = 0.01
    proto._maintenance_task = event_loop.create_task(proto._maintenance_loop())

    await asyncio.sleep(0.15)

    assert bytearray.fromhex(duofern_stick.duoStatusRequest) in transport.writes
    proto.connection_lost(None)
    await asyncio.gather(proto.send_loop, proto._maintenance_task, return_exceptions=True)


@pytest.mark.asyncio
async def test_set_name_updates_parser_without_reinitializing(event_loop):
    proto = DuofernStickAsync(event_loop, system_code="ffff", config_file_json=tempfile.mktemp())
    proto.duofern_parser.add_device("010203", "old name")
    proto.duofern_parser.modules["by_code"]["010203"]["state"] = "on"

    proto.set_name("010203", "new name")

    assert proto.duofern_parser.modules["by_code"]["010203"]["name"] == "new name"
    assert proto.duofern_parser.modules["by_code"]["010203"]["state"] == "on"
    assert proto.config["devices"] == [{"id": "010203", "name": "new name"}]
    proto.connection_lost(None)
    await asyncio.gather(proto.send_loop, return_exceptions=True)


@pytest.mark.asyncio
async def test_pairing_timers_use_event_loop_and_honor_timeout(event_loop, monkeypatch):
    proto = DuofernStickAsync(event_loop, system_code="ffff", config_file_json=tempfile.mktemp())
    transport = AsyncTransportMock()
    proto.transport = transport
    proto._ready.set()
    monkeypatch.setattr(duofern_stick.threading, "Timer",
                        lambda *args, **kwargs: pytest.fail("thread timer used by async stick"))

    proto.pair(timeout=0.01)
    proto.unpair(timeout=0.03)
    await asyncio.sleep(0.2)

    assert not proto.pairing
    assert not proto.unpairing
    assert bytearray.fromhex(duofern_stick.duoStopPair) in transport.writes
    assert bytearray.fromhex(duofern_stick.duoStopUnpair) in transport.writes
    proto.connection_lost(None)
    await asyncio.gather(proto.send_loop, return_exceptions=True)


@pytest.mark.asyncio
async def test_handshake_is_bounded_and_disconnect_cancels_it(event_loop):
    proto = DuofernStickAsync(event_loop, system_code="ffff", config_file_json=tempfile.mktemp())
    transport = AsyncTransportMock()
    transport.unittesting = True
    transport.allow_setup.set()
    proto.handshake_reply_timeout = 0.01
    proto.handshake_attempts = 2
    proto.connection_made(transport)
    await transport.setup_started.wait()

    with pytest.raises(DuofernException):
        await asyncio.wait_for(proto.handshake(), timeout=1)
    assert proto.available.done()
    assert not proto.available.cancelled()
    proto.connection_lost(None)
    await asyncio.gather(proto.send_loop, return_exceptions=True)


@pytest.mark.asyncio
async def test_connection_loss_cancels_handshake_and_availability(event_loop):
    proto = DuofernStickAsync(event_loop, system_code="ffff", config_file_json=tempfile.mktemp())
    transport = AsyncTransportMock()
    transport.unittesting = True
    transport.allow_setup.set()
    proto.connection_made(transport)
    await transport.setup_started.wait()
    await asyncio.sleep(0.1)
    assert proto._initialization_task is not None
    assert not proto._initialization_task.done()

    proto.connection_lost(None)
    await asyncio.gather(proto.send_loop, proto._initialization_task, return_exceptions=True)

    assert proto.available.cancelled()


@pytest.mark.asyncio
async def test_automatic_and_explicit_handshake_share_task(event_loop):
    proto = DuofernStickAsync(event_loop, system_code="ffff", config_file_json=tempfile.mktemp())
    transport = ReplyingTransportMock(proto)
    transport.allow_setup.set()
    proto.connection_made(transport)
    await transport.setup_started.wait()

    await asyncio.gather(proto.handshake(), proto.handshake())

    assert proto.initialized
    assert proto.available.result() is True
    assert transport.pin_settings == {"rts": False}
    proto.connection_lost(None)
    await asyncio.gather(proto.send_loop, return_exceptions=True)


@pytest.mark.parametrize(("recording"), [False, True])
@pytest.mark.asyncio
async def test_init_against_mocked_stick(event_loop,recording, configfile):
    proto = DuofernStickAsync(event_loop, system_code="ffff", config_file_json=configfile,
                              recording=recording)
    proto.transport = TransportMock(proto)
    proto._ready = asyncio.Event()

    init_ = asyncio.ensure_future(proto.handshake())

    proto._ready.set()


    def cb(a):
        logging.info(a)

    proto.available.add_done_callback(cb)
    await init_
    proto.connection_lost(None)
    await asyncio.gather(proto.send_loop, proto._maintenance_task, return_exceptions=True)


def test_raises_when_run_without_code():
    loop = asyncio.get_event_loop()

    with pytest.raises(DuofernException):
        proto = DuofernStickAsync(loop, config_file_json=tempfile.mktemp(), recording=False)


def test_raises_when_run_with_wrong_code():
    loop = asyncio.get_event_loop()

    with pytest.raises(AssertionError):
        proto = DuofernStickAsync(loop,
                                  config_file_json=os.path.join(os.path.abspath(os.path.dirname(__file__)), 'files',
                                                                'duofern.json'),
                                  recording=False, system_code="faaf")


def test_raises_when_run_with_long_code():
    loop = asyncio.get_event_loop()

    with pytest.raises(AssertionError):
        proto = DuofernStickAsync(config_file_json=tempfile.mktemp(), recording=False, system_code="faaaf")
