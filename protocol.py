"""Route only complete SelfieCom reports on the connection marked by our probe."""

import struct


class PacketBinding:
    def __init__(self):
        self.clear()

    def clear(self):
        self.handle = None
        self.marker = None
        self.held = False

    def begin_probe(self, marker):
        self.marker = bytes.fromhex('06 01 00 ff ff 00 28') + marker.bytes[::-1]

    def observe(self, kind, packet):
        if kind == 2 and len(packet) >= 6 and packet[0] == 5 and packet[2] == 0:
            if int.from_bytes(packet[3:5], 'little') & 0xfff == self.handle:
                self.clear()
            return False
        if kind not in (3, 4) or len(packet) < 9:
            return False

        header, acl_length, att_length, channel = struct.unpack_from('<HHHH', packet)
        handle = header & 0xfff
        if (handle > 0xeff or header & 0xd000 or channel != 4 or
                acl_length != 4 + att_length or len(packet) != 8 + att_length):
            return False
        att = packet[8:]
        if kind == 4:
            if att == self.marker:
                self.handle = handle
                self.marker = None
                self.held = False
            return False

        if (self.handle != handle or len(att) != 5 or att[0] not in (0x1b, 0x1d) or
                att[1:3] != b'\x13\x00' or att[4] != 0):
            return False
        if att[3] == 0:
            self.held = False
        elif att[3] == 1 and not self.held:
            self.held = True
            return True
        return False


def bthport_packet(raw):
    """Decode only the verified version-0 Event 402 layout."""
    if len(raw) >= 10 and int.from_bytes(raw[4:8], 'little') == len(raw) - 8:
        return raw[3], raw[8:]
    return None
