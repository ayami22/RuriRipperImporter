"""Project a declared one-image expression atlas into a local material instance."""

import bpy

from . import material_builder


_INPUTS = {"frame", "scale_u", "scale_v", "offset_u", "offset_v"}
_TAG = "ruri_face_atlas"


def _texture(tree):
    images = [n for n in tree.nodes if n.type == 'TEX_IMAGE' and n.image and n.outputs[0].is_linked]
    if len(images) == 1:
        return images[0]
    return None


def _outputs(tree):
    tagged = [n for n in tree.nodes if _TAG in n]
    if (len(tagged) != len(_INPUTS) or any(n.type != 'VALUE' for n in tagged)
            or {n[_TAG] for n in tagged} != _INPUTS):
        raise ValueError('Damaged or ambiguous atlas controls; scan the rig again.')
    return {n[_TAG]: n.outputs[0] for n in tagged}


def _build(tree, rows, columns, first, entries):
    texture = _texture(tree)
    x, y = texture.location

    def node(kind, dx, dy):
        n = tree.nodes.new(kind)
        n.location = x + dx, y + dy
        return n

    def connect(value, socket):
        if isinstance(value, (float, int)):
            socket.default_value = value
        else:
            tree.links.new(value, socket)

    def calc(op, left, right, dx, dy):
        n = node('ShaderNodeMath', dx, dy)
        n.operation = op
        connect(left, n.inputs[0])
        connect(right, n.inputs[1])
        return n.outputs[0]

    values = {}
    for i, row in enumerate(entries):
        n = node('ShaderNodeValue', -1910, 200 - i * 150)
        n.label = row['ctrl']
        n[_TAG] = row['input']
        n.outputs[0].default_value = row['default']
        values[row['input']] = n.outputs[0]
    index = calc('SUBTRACT', values['frame'], first, -1680, 670)
    index = calc('ROUND', index, 0, -1470, 670)
    index = calc('MAXIMUM', index, 0, -1260, 670)
    index = calc('MINIMUM', index, rows * columns - 1, -1050, 670)
    col = calc('MODULO', index, columns, -830, 690)
    line = calc('DIVIDE', index, columns, -830, 470)
    line = calc('FLOOR', line, 0, -620, 470)
    line = calc('SUBTRACT', rows - 1, line, -410, 470)
    uv = node('ShaderNodeTexCoord', -2100, -600)
    split = node('ShaderNodeSeparateXYZ', -1890, -600)
    tree.links.new(uv.outputs['UV'], split.inputs[0])
    combine = node('ShaderNodeCombineXYZ', -200, 0)
    for i, (axis, cell, count) in enumerate((('u', col, columns), ('v', line, rows))):
        height = -230 * i
        t = calc('SUBTRACT', split.outputs[i], 0.5, -1690, height)
        t = calc('MULTIPLY', t, values['scale_' + axis], -1500, height)
        t = calc('ADD', t, 0.5, -1310, height)
        t = calc('ADD', t, values['offset_' + axis], -1120, height)
        margin = min(0.5, 0.5 * count / max(1, texture.image.size[i]))
        t = calc('MAXIMUM', t, margin, -930, height)
        t = calc('MINIMUM', t, 1 - margin, -740, height)
        t = calc('ADD', t, cell, -550, height)
        t = calc('DIVIDE', t, count, -360, height)
        tree.links.new(t, combine.inputs[i])
    tree.links.new(combine.outputs[0], texture.inputs['Vector'])
    # An emissive display must also be visible under an unlit visor. Only touch
    # the fresh fallback copy, never replace a supplied shader or an artist's link.
    surfaces = [n for n in tree.nodes if n.type == 'BSDF_PRINCIPLED']
    if len(surfaces) == 1 and 'Emission Color' in surfaces[0].inputs:
        surface = surfaces[0]
        colour = surface.inputs['Emission Color']
        strength = surface.inputs['Emission Strength']
        if not colour.is_linked and not strength.is_linked and strength.default_value == 0:
            tree.links.new(texture.outputs['Color'], colour)
            strength.default_value = 1.0
    tree[_TAG] = True


class AtlasBinding:
    def __init__(self, meshes, rows):
        groups = {}
        for row in rows:
            key = row['renderer'], int(row['slot']), row['material']
            groups.setdefault(key, []).append(row)
        self.targets = []
        self.labels = {}
        for (renderer, index, key), entries in groups.items():
            if (index < 0 or len(entries) != len(_INPUTS) or {r['input'] for r in entries} != _INPUTS
                    or len({r['ctrl'] for r in entries}) != len(_INPUTS)
                    or len({(r['rows'], r['columns'], r['first']) for r in entries}) != 1):
                continue
            candidates = [o for o in meshes if o.get('ruri_renderer', o.name) == renderer
                          and index < len(o.material_slots) and o.material_slots[index].material
                          and o.material_slots[index].material.get(material_builder.SOURCE_KEY_PROPERTY) == key]
            if len(candidates) != 1:
                continue
            obj = candidates[0]
            tree = obj.material_slots[index].material.node_tree
            texture = _texture(tree) if tree else None
            if not texture or (not tree.get(_TAG) and texture.inputs[0].is_linked):
                continue
            if tree.get(_TAG):
                try:
                    _outputs(tree)
                except ValueError:
                    continue
            self.targets.append((obj, index, key, entries))
            for row in entries:
                self.labels[row['ctrl']] = f"{renderer} [{index}] · {row['input']}"

    @property
    def ctrls(self):
        return set(self.labels)

    def label_for(self, ctrl):
        return self.labels.get(ctrl, '')

    def sockets(self):
        for obj, index, key, entries in self.targets:
            if index >= len(obj.material_slots):
                raise ValueError('Material slot removed; scan the rig again.')
            slot = obj.material_slots[index]
            material = slot.material
            if not material or material.get(material_builder.SOURCE_KEY_PROPERTY) != key:
                raise ValueError('Material slot changed; scan the rig again.')
            tree = material.node_tree
            texture = _texture(tree) if tree else None
            if not texture or (not tree.get(_TAG) and texture.inputs[0].is_linked):
                raise ValueError('Atlas texture changed; scan the rig again.')
            if not tree.get(_TAG) or slot.link != 'OBJECT' or material.users > 1:
                copy = material.copy()
                row = entries[0]
                link = slot.link
                try:
                    if not copy.node_tree.get(_TAG):
                        _build(copy.node_tree, int(row['rows']), int(row['columns']), row['first'], entries)
                    outputs = _outputs(copy.node_tree)
                    slot.link = 'OBJECT'
                    slot.material = copy
                except Exception:
                    if slot.link != link:
                        slot.link = link
                    bpy.data.materials.remove(copy)
                    raise
                tree = copy.node_tree
            else:
                outputs = _outputs(tree)
            yield tree, [(row, outputs[row['input']]) for row in entries]

    def apply(self, weights):
        for tree, sockets in self.sockets():
            animation = tree.animation_data
            if animation and animation.action and animation.action.get(_TAG):
                animation.action = None
            for row, socket in sockets:
                socket.default_value = weights.get(row['ctrl'], row['default'])
