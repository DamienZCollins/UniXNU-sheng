# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Read a bounded Apple device tree without opening disks, network or application services."""
import struct


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def parse_adt(data):
    nodes = {}
    def node(at, parent, depth):
        require(depth <= 16 and at + 8 <= len(data), 'ADT node bounds')
        props, children = struct.unpack_from('<II', data, at); at += 8
        require(props <= 128 and children <= 128, 'ADT count bounds')
        values = {}
        for _ in range(props):
            require(at + 36 <= len(data), 'ADT property header bounds')
            raw, size = struct.unpack_from('<32sI', data, at); at += 36
            key = raw.split(b'\0',1)[0].decode('ascii')
            require(key and key not in values and at + ((size + 3) & ~3) <= len(data), 'ADT property bounds/duplicate')
            values[key] = data[at:at+size]; at += (size + 3) & ~3
        require(values.get('name', b'').endswith(b'\0'), 'ADT node name')
        path = parent + '/' + values['name'][:-1].decode('ascii')
        require(path not in nodes and len(nodes) < 512, 'ADT duplicate/node budget')
        nodes[path] = values
        for _ in range(children):
            at = node(at, path, depth + 1)
        return at
    require(node(0, '', 0) == len(data), 'ADT trailing bytes')
    return nodes
