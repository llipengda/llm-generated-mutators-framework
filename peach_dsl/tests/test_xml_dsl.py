"""Static XML, physical path mapping, and real .NET round trips."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from xml.etree import ElementTree as ET

from peach_dsl import (
    XML, Array, Blob, Block, DecimalString, Int16, Occurs, Optional, PacketUnion, Schema, String, Union,
    compute, evaluate_schema, get_mutation_nodes, get_node_types, to_peach_artifacts, to_peach_data_model,
)
from peach_dsl.compiler import (
    DSLValidationError, compile_entry, load_dsl_root, validate_dsl_module, validate_dsl_source,
)
from peach_dsl.error_report import evaluate_with_report


@XML.Element("p:device", ns="urn:devices")
class Device(Schema):
    device_id = XML.Attribute("device-id", DecimalString(11))
    label = XML.Attribute(String())
    code = XML.CDATA(String())

    @XML.Element
    class name(Schema):
        value = String()


class Pair(Schema):
    source = Device()
    destination = Device(device_id=22)


STATIC = '''from typing import assert_type
from peach_dsl import XML, Schema, MemberRef, DecimalString, String, fixed

@XML.Element("rpc")
class Rpc(Schema):
    message_id = XML.Attribute("message-id", DecimalString(101, constraint=lambda value: value > 0))

    @XML.Element
    class get(Schema):
        @XML.Element
        class filter(Schema):
            kind = XML.Attribute("type", String(fixed("subtree")))
            interfaces = XML.Empty()
            code = XML.CDATA(String())
            value = String()

rpc = Rpc()
assert_type(rpc.message_id, MemberRef[int])
assert_type(rpc.get.filter.kind, MemberRef[str])
assert_type(rpc.get.filter.code, MemberRef[str])
ROOT = Rpc
'''

SAMPLE = ('<rpc message-id="123"><get><filter type="subtree"><interfaces />'
          '<![CDATA[a < b]]>中文&amp;abc</filter></get></rpc>').encode()


CONTAINERS = '''from peach_dsl import XML, Schema, Array, Occurs, Optional, Union, String, MemberRef
from typing import assert_type

@XML.Element("item")
class Item(Schema):
    key = XML.Attribute("id", String())
    value = String()

@XML.Element("note")
class Note(Schema):
    value = String()

@XML.Element("r")
class Record(Schema):
    items = Array[Item, Occurs(0, 3)]()
    note = Optional[Note]()
    @Union
    class body(Schema):
        a = Item()
        b = Note()

record = Record()
assert_type(record.items.internal().key, MemberRef[str])
assert_type(record.note.value, MemberRef[str])
assert_type(record.body.a.key, MemberRef[str])
ROOT = Record
'''


SIMPLE = '''from typing import assert_type
from peach_dsl import XML, Array, DecimalString, MemberRef, Occurs, Optional, Schema, String, Union, fixed

@XML.Element("r")
class Readings(Schema):
    label = XML.Element(String())
    count = XML.Element("p:Count", DecimalString(constraint=lambda n: 0 <= n <= 8), ns="urn:read")
    note = Optional[XML.Element("Note", String())]()
    values = Array[XML.Element("V", DecimalString()), Occurs(1, 3)]()
    @Union
    class kind(Schema):
        a = XML.Element("A", String(fixed("ok")))
        b = XML.Element("B", DecimalString())

reading = Readings()
assert_type(reading.label, MemberRef[str])
assert_type(reading.count, MemberRef[int])
assert_type(reading.note, MemberRef[str])
assert_type(reading.values.internal(), MemberRef[int])
assert_type(reading.kind.a, MemberRef[str])
assert_type(reading.kind.b, MemberRef[int])
ROOT = Readings
'''

READING = ("<r xmlns:x='urn:read'>\r\n  <label>中文&amp;A</label><x:Count>2</x:Count>"
           "<Note>yes</Note>\n  <V>1</V><V>2</V>\n  <A>ok</A></r>\r\n").encode()


class XmlDslTests(unittest.TestCase):
    def test_element_types_containers_and_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "entry.py"
            path.write_text(SIMPLE)
            reading = load_dsl_root(path)
            nodes = {n.path: n for n in get_mutation_nodes(reading)}
            for physical, logical in (
                ("label.value", "label"), ("count.value", "count"),
                ("note.note_internal.value", "note"), ("values[].value", "values"),
                ("kind.a.value", "kind.a"), ("kind.b.value", "kind.b"),
            ):
                leaf = nodes["Readings.value." + physical]
                self.assertEqual(leaf.dsl_path, logical)
                self.assertEqual(leaf.runtime_type, "String")
            path.write_text(SIMPLE + """
from peach_dsl import Blob, Int16
bad_nested = XML.Element(XML.Attribute(String()))
bad_blob = XML.Element("x", Blob())
bad_integer = XML.Element(Int16())
bad_value = reading.count.value
bad_item = reading.values.internal().value
bad_kind = reading.kind.a.missing
""")
            with self.assertRaises(DSLValidationError) as error:
                validate_dsl_source(path)
            for i in range(3, 9):
                self.assertIn(f"entry.py:{len(SIMPLE.splitlines()) + i}:", str(error.exception))

    def test_element_named_value_does_not_own_its_siblings(self):
        @XML.Element("r")
        class Root(Schema):
            value = XML.Element("v", String())
            other = XML.Element("o", String())

        report = evaluate_with_report(Root, """-+ DataModel 'Root', Bytes: 0/23, Bits: 0/184
 |-+ Xml 'value', Bytes: 0/23, Bits: 0/184
 | |-+ XmlElement 'value', Bytes: 3/23, Bits: 24/184
 | | |-- String 'value', Bytes: 6/23, Bits: 48/184
 | |-+ XmlElement 'other', Bytes: 11/23, Bits: 88/184
 | | |-- String 'value', Bytes: 14/23, Bits: 112/184""")
        self.assertEqual([n.byte_start for n in report.for_path("value")], [3, 6])
        self.assertEqual([n.byte_start for n in report.for_path("other")], [11, 14])

    def test_element_conditional_source_and_reuse(self):
        @XML.Element("r")
        class Record(Schema):
            flag = XML.Element("F", String())
            note = Optional[XML.Element(String())](when=flag == "yes")

        class PairOfRecords(Schema):
            first = Record()
            second = Record()

        nodes = {n.path: n for n in get_mutation_nodes(PairOfRecords)}
        for field in ("first", "second"):
            prefix = "PairOfRecords." + field
            self.assertEqual(nodes[prefix + ".note"].source_path, prefix + ".flag.value")
            self.assertEqual(nodes[prefix + ".note.note_internal.value"].dsl_path, field + ".note")

    def test_element_equivalence_overrides_and_references(self):
        @XML.Element("m")
        class Short(Schema):
            n = XML.Element("N", DecimalString(2, field_id="counter"))
            @XML.Element("child")
            class child(Schema):
                v = XML.Element(String())
            tail = Optional[XML.Element("Tail", String())]()

        @XML.Element("Tail")
        class Tail(Schema):
            value = String()

        @XML.Element("m")
        class Long(Schema):
            @XML.Element("N")
            class n(Schema):
                value = DecimalString(2, field_id="counter")
            @XML.Element("child")
            class child(Schema):
                @XML.Element("v")
                class v(Schema):
                    value = String()
            tail = Optional[Tail]()

        self.assertEqual(to_peach_data_model(Short, name="M"), to_peach_data_model(Long, name="M"))
        self.assertEqual(Short().n.path, ("n",))
        self.assertEqual(Short().child.v.path, ("child", "v"))
        self.assertIn('value="4"', to_peach_data_model(Short(n=4)))
        self.assertIn('value="5"', to_peach_data_model(Short(n=DecimalString(5))))
        with self.assertRaisesRegex(TypeError, "original text type"):
            to_peach_data_model(Short(n=String()))
        for wrong in (Blob(), Int16(), XML.Attribute(String()), XML.Empty(), XML.CDATA(String()), XML.Document()):
            with self.assertRaises(TypeError):
                XML.Element("tag", wrong)
        @XML.Element("x")
        class BadName(Schema):
            v = XML.Element("p:v", String())

        with self.assertRaisesRegex(ValueError, "namespace"):
            to_peach_data_model(BadName)

        @compute
        def inc(value: int) -> int:
            return value + 1

        class Envelope(Schema):
            doc = Short()
            next_n = Int16(inc(doc.n))

        pit = ET.fromstring(to_peach_artifacts(Envelope).xml)
        self.assertEqual(pit.find(".//{*}Param[@name='ref']").get("value"), "doc.n.value")

    def test_document_boundary_inference_and_paths(self):
        for header in (True, False):
            document = ET.fromstring(to_peach_data_model(Device, include_header=header))
            self.assertEqual(document.find(".//{*}Xml").get("boundary"), "remainder")
            self.assertFalse(document.findall(".//{*}XmlElement[@boundary]"))
            pair = ET.fromstring(to_peach_data_model(Pair, include_header=header))
            self.assertFalse(pair.findall(".//{*}Xml[@boundary]"))

        @XML.Element("tail", boundary="remainder")
        class Tail(Schema):
            key = XML.Attribute(String())

        @XML.Element[4]("x")
        class Sized(Schema):
            pass

        class Frame(Schema):
            many = Array[Device, Occurs(1, 2)]()
            fixed_width = Array[Sized, 2]()
            maybe = Optional[Device]()

            @Union
            class either(Schema):
                first = Device()
                second = Sized()

            frame = Block[20](payload=Tail())
            end = Int16()

        frame = ET.fromstring(to_peach_data_model(Frame, include_header=False))
        self.assertEqual(frame.findall(".//Xml[@boundary]"), [frame.find("Block/Xml")])
        self.assertEqual(frame.find("Block/Xml").get("boundary"), "remainder")
        self.assertEqual(frame.find("Xml[@name='fixed_width']").get("length"), "4")
        self.assertEqual(frame.find("Choice/Xml[@name='second']").get("length"), "4")
        self.assertIsNone(ET.fromstring(to_peach_data_model(Sized, include_header=False)).find("Xml").get("boundary"))
        paths = {member.path for member in evaluate_schema(Frame).walk()}
        self.assertIn("Frame.many[].device_id.value", paths)
        self.assertIn("Frame.either.first.code.value", paths)
        self.assertIn("Frame.frame.payload.key.value", paths)
        self.assertEqual(Frame().many.internal().device_id.path, ("many", "device_id"))

    def test_boundary_type_hints(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "entry.py"
            for mode in ('"auto"', '"remainder"'):
                path.write_text(STATIC.replace('("rpc")', f'("rpc", boundary={mode})'))
                validate_dsl_source(path)
            for mode in ('"unknown"', '42'):
                path.write_text(STATIC.replace('("rpc")', f'("rpc", boundary={mode})'))
                with self.assertRaisesRegex(DSLValidationError, "boundary"):
                    validate_dsl_source(path)

    def test_boundary_conflicts(self):
        with self.assertRaisesRegex(ValueError, "boundary"):
            XML.Element("x", boundary="bad")
        with self.assertRaisesRegex(ValueError, "length"):
            XML.Element[4]("x", boundary="remainder")
        with self.assertRaisesRegex(ValueError, "length"):
            XML.Element[Int16()]("x", boundary="remainder")

        @XML.Element("doc", boundary="remainder")
        class Final(Schema):
            pass

        @XML.Element("root")
        class InvalidNested(Schema):
            @XML.Element("nested", boundary="auto")
            class child(Schema):
                pass

        class InvalidTail(Schema):
            payload = Final()
            tail = Int16()

        class InvalidArray(Schema):
            docs = Array[Final, Occurs(0, 3)]()

        class InvalidBranch(Schema):
            doc = Union(left=Final(), right=Device())
            tail = Int16()

        for model in (InvalidNested, InvalidTail, InvalidArray, InvalidBranch):
            with self.subTest(model=model), self.assertRaisesRegex(ValueError, "boundary"):
                to_peach_data_model(model)

    def test_container_types_and_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "entry.py"
            path.write_text(CONTAINERS)
            validate_dsl_source(path)
            scope: dict[str, object] = {}
            exec(CONTAINERS, scope)
            record = scope["Record"]
            assert isinstance(record, Schema)
            paths = {member.path for member in evaluate_schema(record).walk()}
            self.assertIn("Record.value.items[].key.value", paths)
            self.assertIn("Record.value.note.note_internal.value", paths)
            self.assertIn("Record.value.body.a.key.value", paths)
            path.write_text(CONTAINERS + "bad = record.items.internal().absent\n")
            with self.assertRaises(DSLValidationError):
                validate_dsl_source(path)

    def test_strict_types_and_module_discovery(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "entry.py"
            path.write_text(STATIC)
            self.assertIn("Rpc", validate_dsl_module(path))
            path.write_text(STATIC + """
from peach_dsl import Blob, Int32
bad_int = XML.Attribute(Int32())
bad_blob = XML.Attribute(Blob())
bad_cdata = XML.CDATA(DecimalString())
bad_path = rpc.get.filter.missing
bad_wrapper = rpc.message_id.value
""")
            with self.assertRaises(DSLValidationError) as failure:
                validate_dsl_source(path)
            for line in range(len(STATIC.splitlines()) + 3, len(STATIC.splitlines()) + 8):
                self.assertIn(f"entry.py:{line}:", str(failure.exception))

    def test_reuse_overrides_and_paths(self):
        model = ET.fromstring(to_peach_data_model(Pair, include_header=False))
        for name, value in (("source", "11"), ("destination", "22")):
            node = model.find(f"Xml[@name='{name}']")
            self.assertEqual(node.get("elementName"), "p:device")
            self.assertEqual(node.get("ns"), "urn:devices")
            self.assertEqual(node.find("XmlAttribute").get("attributeName"), "device-id")
            self.assertEqual(node.find("XmlAttribute/String").get("value"), value)
        paths = {member.path for member in evaluate_schema(Pair).walk()}
        self.assertIn("Pair.source.device_id.value", paths)
        self.assertIn("Pair.destination.code.value", paths)
        self.assertIn("Pair.destination.name.value", paths)
        self.assertNotIn("Pair.destination.name.value.value", paths)
        self.assertEqual(Pair().destination.device_id.path, ("destination", "device_id"))
        self.assertIn("Pair.source.device_id.value", dict((p, k) for k, p in get_node_types(Pair)))

    def test_report_distinguishes_generated_and_real_value(self):
        report = evaluate_with_report(Pair, """-+ DataModel 'Pair', Bytes: 0/10, Bits: 0/80
 | -+ XmlElement 'destination', Bytes: 0/10, Bits: 0/80
 | | -+ XmlAttribute 'device_id', Bytes: 0/10, Bits: 0/80
 | | | |-- String 'value', Bytes: 0/10, Bits: 0/80
 | | -+ XmlCharacterData 'code', Bytes: 0/10, Bits: 0/80
 | | | |-- String 'value', Bytes: 0/10, Bits: 0/80
 | | -+ XmlElement 'name', Bytes: 0/10, Bits: 0/80
 | | | |-- String 'value', Bytes: 0/10, Bits: 0/80""")
        self.assertEqual(len(report.for_path("destination.device_id")), 2)
        self.assertEqual(len(report.for_path("destination.code")), 2)
        self.assertEqual(len(report.for_path("destination.name.value")), 1)
        self.assertFalse(report.for_path("source.device_id"))

    def test_optional_attribute_and_array_values_keep_their_own_paths(self):
        @XML.Element("i")
        class Item(Schema):
            key = XML.Attribute(String())
            value = String()

        @XML.Element("r")
        class Root(Schema):
            key = Optional[XML.Attribute("id", String())]()
            value = String()
            items = Array[Item, 2]()

        report = evaluate_with_report(Root, """-+ DataModel 'Root', Bytes: 0/48, Bits: 0/384
 |-+ Xml 'value', Bytes: 0/48, Bits: 0/384
 | |-+ Choice 'key', Bytes: 3/48, Bits: 24/384
 | | |-+ XmlAttribute 'key_internal', Bytes: 3/48, Bits: 24/384
 | | | |-- String 'value', Bytes: 7/48, Bits: 56/384
 | |-- String 'value', Bytes: 10/48, Bits: 80/384
 | |-+ Array 'items', Bytes: 11/48, Bits: 88/384
 | | |-+ XmlElement 'items_0', Bytes: 11/48, Bits: 88/384
 | | | |-+ XmlAttribute 'key', Bytes: 14/48, Bits: 112/384
 | | | | |-- String 'value', Bytes: 19/48, Bits: 152/384
 | | | |-- String 'value', Bytes: 22/48, Bits: 176/384
 | | |-+ XmlElement 'items_1', Bytes: 27/48, Bits: 216/384
 | | | |-+ XmlAttribute 'key', Bytes: 30/48, Bits: 240/384
 | | | | |-- String 'value', Bytes: 35/48, Bits: 280/384
 | | | |-- String 'value', Bytes: 38/48, Bits: 304/384""")
        positions = {path: [n.byte_start for n in report.for_path(path) if n.kind == "String"]
                     for path in ("key", "value", "items.key", "items.value")}
        self.assertEqual(positions, {"key": [7], "value": [10], "items.key": [19, 35], "items.value": [22, 38]})
        self.assertIsNone(report.report.roots[0].children[0].dsl_path)
        paths = {node.path: node.dsl_path for node in get_mutation_nodes(Root)}
        self.assertEqual(paths["Root.value.key.key_internal.value"], "key")
        self.assertEqual(paths["Root.value.items[].key.value"], "items.key")
        self.assertEqual(paths["Root.value.items[].value"], "items.value")

    def test_computed_reference_uses_the_physical_leaf(self):
        @compute
        def next_id(value: int) -> int:
            return value + 1

        class WithComputed(Schema):
            device = Device()
            following = Int16(next_id(device.device_id))

        xml = ET.fromstring(to_peach_artifacts(WithComputed).xml)
        refs = [node.get("value") for node in xml.findall(".//{*}Param[@name='ref']")]
        self.assertEqual(refs, ["device.device_id.value"])

    def test_packet_library(self):
        class Other(Schema):
            data = XML.Document()

        @PacketUnion
        class Packets(Schema):
            choice = Union(one=Pair, two=Other)

        library = ET.fromstring(to_peach_data_model(Packets))
        self.assertTrue(library.findall(".//{*}Xml"))
        self.assertFalse(library.findall(".//{*}Xml[@boundary]"))
        paths = {member.path for member in evaluate_schema(Packets).walk()}
        self.assertIn("Packets.choice.one.source.label.value", paths)
        self.assertIn("Packets.choice.two.data", paths)

    def test_invalid_shapes(self):
        self.assertFalse(hasattr(XML, "Text"))
        for field in (Blob(), Int16(), XML.Document()):
            with self.assertRaises(TypeError):
                XML.Attribute(field)
            with self.assertRaises(TypeError):
                XML.Element(field)
        for call in (
            lambda: XML.Element[4]("x", String()),
            lambda: XML.Element("x", String(), boundary="auto"),
            lambda: XML.Element("x", String(), field_id="id"),
            lambda: XML.Element("x", String(), mutable=True),
        ):
            with self.assertRaises(TypeError):
                call()
        for fields in (
            {"a": String(), "b": String()},
            {"a": XML.Attribute("id", String()), "b": XML.Attribute("id", String())},
            {"items": Array[Int16]()}, {"bad": Int16()}, {"dynamic": XML.Document()},
            {"bad": XML.Empty("p:x")}, {"bad": XML.Empty("x y")},
            {"bad": XML.CDATA(String("]]>"))},
        ):
            with self.subTest(fields=fields), self.assertRaises((TypeError, ValueError)):
                to_peach_data_model(XML.Element(type("Bad", (Schema,), fields)))

        class Wrong(Schema):
            attr = XML.Attribute(String())

        with self.assertRaisesRegex(ValueError, "XML.Element"):
            to_peach_data_model(Wrong)
        with self.assertRaisesRegex(TypeError, "original text type"):
            to_peach_data_model(Device(device_id=Int16()))

    def test_relation_source_rejected(self):
        class Wrong(Schema):
            device = Device()
            data = Blob[device.device_id]()

        with self.assertRaisesRegex(ValueError, "cannot drive"):
            to_peach_data_model(Wrong)

    def test_real_validator(self):
        from core.peach_runtime import peach_sdk_dir, runtime_directory

        sdk = peach_sdk_dir()
        validator = "Peach.LLM.Validations.DataModel.dll"
        if not shutil.which("dotnet") or not (sdk / validator).is_file():
            self.skipTest("requires ./setup.sh and dotnet")
        framed = '''from peach_dsl import XML, Schema, Int16, String, fixed
class Frame(Schema):
    size = Int16(endian="big")
    @XML.Element[size]("r")
    class body(Schema):
        text = String()
    end = String(fixed("!"))
ROOT = Frame
'''
        dynamic = framed.replace('    @XML.Element[size]("r")\n    class body(Schema):\n        text = String()', '    body = XML.Document[size]()')
        conditional = """from peach_dsl import XML, Schema, String, Array, Optional, Occurs
@XML.Element("r")
class Conditional(Schema):
    flag = XML.Attribute(String())
    label = Optional[XML.Attribute(String())]()
    extra = Optional[XML.Empty()](when=flag == "yes")
    item = Array[XML.Empty(), Occurs(0, 2)]()
ROOT = Conditional
"""
        sized_block = """from peach_dsl import XML, Block, Schema, String, fixed
@XML.Element("r", boundary="remainder")
class Doc(Schema):
    key = XML.Attribute("id", String(fixed("yes")))
class Packet(Schema):
    head = String(fixed("HH"))
    frame = Block[15](doc=Doc())
    tail = String(fixed("!"))
ROOT = Packet
"""
        text_condition = """from peach_dsl import XML, Schema, String, Optional
@XML.Element("r")
class Record(Schema):
    flag = XML.Element("F", String())
    note = Optional[XML.Element(String())](when=flag == "yes")
ROOT = Record
"""
        diagnostic = """from peach_dsl import XML, Schema, String, Optional, fixed
@XML.Element("r")
class Label(Schema):
    key = Optional[XML.Attribute("id", String())]()
    value = String(fixed("ok"))
ROOT = Label
"""
        namespaced = '''from peach_dsl import XML, Schema, String
@XML.Element("p:r", ns="urn:test")
class Namespaced(Schema):
    label = XML.Attribute("xml:lang", String(), ns="http://www.w3.org/XML/1998/namespace")
    value = String()
ROOT = Namespaced
'''
        document = b'<p:r xml:lang="en" xmlns:p="urn:test">ok</p:r>'
        packet = b"\x00\x0a<r>xyz</r>!"
        embedded = """from peach_dsl import XML, Schema, String, fixed
class Frame(Schema):
    @XML.Element("r")
    class body(Schema):
        text = String()
    end = String(fixed("!"))
ROOT = Frame
"""
        final = """from peach_dsl import XML, Schema, Int16, String
class Frame(Schema):
    head = Int16()
    @XML.Element("r", boundary="remainder")
    class body(Schema):
        text = String()
ROOT = Frame
"""
        auto = STATIC.replace('("rpc")', '("rpc", boundary="auto")')
        for entry, model, sample, invalid in (
            (text_condition, "Record", b"<r><F>yes</F><note>msg</note></r>", [
                b"<r><F>yes</F></r>", b"<r><F>no</F><note>msg</note></r>",
            ]),
            (SIMPLE, "Readings", READING, [
                READING.replace(b">ok<", b">no<"),
                READING.replace(b"Count>2<", b"Count>9<"),
                READING.replace(b"<A>ok</A>", b"<C>ok</C>"),
            ]),
            (SIMPLE, "Readings", b"<r xmlns:p='urn:read'><label/><p:Count>1</p:Count><V>5</V><B>8</B></r>", []),
            (CONTAINERS, "Record", b"<r><item id='1'>A&#66;</item><note>hi</note><item id='2'>C</item></r>",
                [b"<r/>", b"<r><item>missing</item></r>"]),
            (CONTAINERS, "Record", b"<r><note>hi</note></r>", [b"<r><extra/></r>"]),
            (conditional, "Conditional", b"<r flag='yes' label='L'><extra/><item/><item/></r>",
                [b"<r flag='yes'/>", b"<r flag='no'><extra/></r>"]),
            (conditional, "Conditional", b"<r flag='no'/>", [b"<r/>"]),
            (STATIC, "Rpc", SAMPLE + b"\r\n<!--end--><?ok done?>\n", [
                SAMPLE.replace(b"123", b"0"), SAMPLE.replace(b"subtree", b"wrong"),
                SAMPLE + b"<bad/>", SAMPLE + b"!",
            ]),
            (auto, "Rpc", SAMPLE, [SAMPLE + b"\n"]),
            (sized_block, "Packet", b"HH<r id='yes'/>\r\n!", [b"HH<r id='bad'/>\r\n!"]),
            (diagnostic, "Label", b"<r>ok</r>", ["<r id='键'>bad</r>".encode()]),
            (embedded, "Frame", b"<r>xyz</r>!", [b"<r>xyz</r>\n!"]),
            (final, "Frame", b"\x00\x00<r>xyz</r>\n", [b"\x00\x00<r>xyz</r>!"]),
            (framed, "Frame", b"\x00\x0c<r>xyz</r>\r\n!", [b"\x00\x0a<r>xyz</r>\r\n!"]),
            (namespaced, "Namespaced", document, [document.replace(b"urn:test", b"urn:other")]),
            (framed, "Frame", packet, [packet.replace(b"xyz", b"xy")]),
            (dynamic, "Frame", packet, [packet.replace(b"</r>", b"</s>")]),
        ):
            with self.subTest(model=model, dynamic=entry == dynamic), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                path = root / "entry.py"
                path.write_text(entry)
                pit = root / "compiled.xml"
                compile_entry(path, pit)
                seeds = root / "seeds"
                seeds.mkdir()
                logs = root / "logs"
                (seeds / "good").write_bytes(sample)
                for i, bad in enumerate(invalid):
                    (seeds / f"bad{i}").write_bytes(bad)
                with runtime_directory(sdk, logs, datamodel=pit) as runtime:
                    result = subprocess.run(
                        ["dotnet", validator, "datamodel.xml", model, str(seeds)],
                        cwd=runtime, env={**os.environ, "PEACH_LOG_DIR": str(logs)},
                        capture_output=True, text=True, timeout=30,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                    self.assertIn("[PASS] good", result.stdout)
                    for i in range(len(invalid)):
                        self.assertIn(f"[FAIL] bad{i}", result.stdout)
                    if entry == SIMPLE and invalid:
                        self.assertIn("XML line 4, column 6, path /r/A/text(), expected 'ok'", result.stdout)
                        self.assertIn("path /r/x:Count/text()", result.stdout)
                        self.assertIn("path /r/C, expected one of <A>, <B>", result.stdout)
                        report = evaluate_with_report(load_dsl_root(path), (logs / "bad0.log").read_text())
                        for field, offsets in (
                            ("label", [READING.index("中文".encode())]),
                            ("count", [READING.index(b"2</x:Count>")]),
                            ("note", [READING.index(b"yes")]),
                            ("values", [READING.index(b"1</V>"), READING.index(b"2</V>")]),
                        ):
                            observed = {n.byte_start for n in report.for_path(field) if n.kind == "String"}
                            self.assertEqual(observed, set(offsets), field)
                        errors = [e for n in report.for_path("kind.a") for e in n.errors]
                        self.assertTrue(errors)
                        self.assertEqual((errors[0].xml_line, errors[0].xml_column, errors[0].xml_path),
                                         (4, 6, "/r/A/text()"))
                        self.assertEqual((errors[0].expected, errors[0].actual), ("ok", "no"))
                    if entry == sized_block:
                        report = evaluate_with_report(load_dsl_root(path), (logs / "bad0.log").read_text())
                        locations = [(n.byte_start, n.byte_total) for n in report.for_path("frame.doc")]
                        self.assertEqual(locations, [(2, len(invalid[0]))])
                        self.assertEqual([n.byte_start for n in report.for_path("frame.doc.key")], [5, 9])
                    if entry == diagnostic:
                        report = evaluate_with_report(load_dsl_root(path), (logs / "bad0.log").read_text())
                        for field, token in (("key", "键".encode()), ("value", b"bad")):
                            starts = {n.byte_start for n in report.for_path(field) if n.kind == "String"}
                            self.assertEqual(starts, {invalid[0].index(token)})
                    if entry == STATIC:
                        report = evaluate_with_report(load_dsl_root(path), (logs / "bad1.log").read_text())
                        nodes = report.for_path("get.filter.kind")
                        self.assertEqual([n.kind for n in nodes], ["XmlAttribute", "String"])
                        self.assertEqual(nodes[0].byte_start, invalid[1].index(b"type="))
                        self.assertEqual(nodes[1].byte_start, invalid[1].index(b"wrong"))
                        self.assertEqual(nodes[1].bit_start, 8 * nodes[1].byte_start)
                        self.assertEqual(nodes[1].byte_total, len(invalid[1]))
                        self.assertFalse(report.for_path("get.filter.kind.value"))
