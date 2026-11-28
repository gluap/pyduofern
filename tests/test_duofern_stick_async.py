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
import logging
import os
import tempfile

import pytest

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

from pyduofern import DuofernStickAsync, DuofernException, duoACK  # import DuofernStickAsync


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
