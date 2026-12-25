"""Generic tool registry tests: schema validation, role/availability enforcement,
approval gating, sanitization — with fake tools unrelated to memory."""
import unittest

from desktop.tools import Tool, ToolRegistry


def make_tool(name="open", roles=("organizer.plan",), available=True,
              execute=None, approval=False, schema=None, effect="read"):
    return Tool(
        name=name,
        description=name + " tool",
        input_schema=schema if schema is not None else {
            "type": "object", "required": ["ids"],
            "properties": {"ids": {"type": "array", "minItems": 1, "maxItems": 4,
                                   "items": {"type": "string"}}}},
        roles=frozenset(roles),
        effect=effect,
        approval=approval,
        retryable=False,
        result_type="json",
        available=lambda context=None: available,
        execute=execute or (lambda args, context=None: {"echo": args}),
    )


class ToolRegistryTest(unittest.TestCase):
    def test_describe_active_only_and_roles(self):
        registry = ToolRegistry([
            make_tool("open"),
            make_tool("hidden", available=False),
            make_tool("other", roles=("tutor.route",)),
        ])
        defs = registry.describe("organizer.plan")
        self.assertEqual([d["name"] for d in defs], ["open"])
        self.assertEqual(registry.describe("organizer.execute"), [])
        self.assertEqual([d["name"] for d in registry.describe("tutor.route")], ["other"])
        # definitions expose no callables or internals
        self.assertEqual(set(defs[0]), {"name", "description", "input_schema", "effect", "approval"})

    def test_fake_unrelated_tool(self):
        # a calculator-style tool with no memory involvement at all
        registry = ToolRegistry([Tool(
            name="add", description="Add two numbers",
            input_schema={"type": "object", "required": ["a", "b"],
                          "properties": {"a": {"type": "number"}, "b": {"type": "number"}}},
            roles=frozenset({"tutor.route"}), effect="read", approval=False,
            retryable=False, result_type="json",
            available=lambda context=None: True,
            execute=lambda args, context=None: {"sum": args["a"] + args["b"]},
        )])
        ok, result = registry.call("add", {"a": 2, "b": 3}, "tutor.route")
        self.assertTrue(ok)
        self.assertEqual(result, {"sum": 5})

    def test_unsupported_schema_fails_closed(self):
        for bad in ({"type": "funky"},
                    {"type": "object", "properties": {"a": {"type": "funky"}}},
                    {"type": "object", "properties": {"a": {"type": "string", "weird": 1}}},
                    {"type": "array"}):
            with self.assertRaises(ValueError):
                ToolRegistry([make_tool(schema=bad)])

    def test_additional_properties_false_is_supported_but_objects_stay_closed(self):
        schema = {"type": "object", "required": ["query"], "additionalProperties": False,
                  "properties": {"query": {"type": "string"}}}
        registry = ToolRegistry([make_tool(schema=schema)])
        ok, _ = registry.call("open", {"query": "x"}, "organizer.plan")
        self.assertTrue(ok)
        self.assertIn("unknown argument", registry.call(
            "open", {"query": "x", "extra": 1}, "organizer.plan")[1])

    def test_dispatch_enforcement(self):
        calls = []
        registry = ToolRegistry([make_tool(execute=lambda args, context=None: calls.append(args) or {"ok": True})])
        ok, result = registry.call("open", {"ids": ["a"]}, "organizer.plan")
        self.assertTrue(ok)
        self.assertEqual(calls, [{"ids": ["a"]}])
        # wrong role / unknown tool
        self.assertEqual(registry.call("open", {"ids": ["a"]}, "organizer.execute"),
                         (False, "tool not available for this role"))
        self.assertEqual(registry.call("open", {"ids": ["a"]}, "tutor.route"),
                         (False, "tool not available for this role"))
        self.assertEqual(registry.call("nope", {}, "organizer.plan"), (False, "unknown tool"))
        # schema validation: missing, unknown, wrong type, bounds
        self.assertIn("missing argument", registry.call("open", {}, "organizer.plan")[1])
        self.assertIn("unknown argument", registry.call("open", {"ids": ["a"], "x": 1}, "organizer.plan")[1])
        self.assertIn("wrong type", registry.call("open", {"ids": "a"}, "organizer.plan")[1])
        self.assertIn("too few items", registry.call("open", {"ids": []}, "organizer.plan")[1])
        self.assertIn("too many items", registry.call("open", {"ids": ["a"] * 5}, "organizer.plan")[1])
        # no implicit retries: exactly one execution happened
        self.assertEqual(len(calls), 1)

    def test_unavailable_and_approval_blocked(self):
        ran = []
        registry = ToolRegistry([
            make_tool("off", available=False),
            make_tool("commit", approval=True, effect="write",
                      execute=lambda args, context=None: ran.append(args) or {"done": True}),
        ])
        self.assertEqual(registry.call("off", {"ids": ["a"]}, "organizer.plan"),
                         (False, "tool not currently available"))
        # model dispatch can never execute an approval-required tool
        self.assertEqual(registry.call("commit", {"ids": ["a"]}, "organizer.plan"),
                         (False, "tool requires user approval"))
        self.assertEqual(ran, [])
        # the approved=True path is reserved for UI-confirmed execution
        ok, result = registry.call("commit", {"ids": ["a"]}, "organizer.plan", approved=True)
        self.assertTrue(ok)
        self.assertEqual(ran, [{"ids": ["a"]}])
        # approval tools are still listed (so the model knows they exist) but
        # unavailable tools are not
        names = [d["name"] for d in registry.describe("organizer.plan")]
        self.assertEqual(names, ["commit"])


    def test_nested_arguments_validated_recursively(self):
        schema = {"type": "object", "required": ["spec"], "properties": {
            "spec": {"type": "object", "required": ["kind"],
                     "properties": {"kind": {"type": "string", "enum": ["note", "folder"]},
                                    "size": {"type": "integer", "minimum": 1, "maximum": 8},
                                    "tags": {"type": "array", "maxItems": 2,
                                             "items": {"type": "string", "maxLength": 3}}},
            },
        }}
        registry = ToolRegistry([make_tool(schema=schema)])
        # valid nested call passes
        ok, _ = registry.call("open", {"spec": {"kind": "note", "size": 3, "tags": ["ab"]}}, "organizer.plan")
        self.assertTrue(ok)
        # nested unknown key rejected (objects with properties are closed)
        self.assertIn("unknown argument", registry.call(
            "open", {"spec": {"kind": "note", "bogus": 1}}, "organizer.plan")[1])
        # nested missing required
        self.assertIn("missing argument", registry.call("open", {"spec": {}}, "organizer.plan")[1])
        # nested enum violation
        self.assertIn("allowed values", registry.call(
            "open", {"spec": {"kind": "skill"}}, "organizer.plan")[1])
        # nested array item validation, recursively
        self.assertIn("too long", registry.call(
            "open", {"spec": {"kind": "note", "tags": ["toolong"]}}, "organizer.plan")[1])
        self.assertIn("wrong type", registry.call(
            "open", {"spec": {"kind": "note", "tags": [4]}}, "organizer.plan")[1])
        # bool is never an integer/number
        self.assertIn("wrong type", registry.call(
            "open", {"spec": {"kind": "note", "size": True}}, "organizer.plan")[1])
        # min/max enforced on numbers
        self.assertIn("too large", registry.call(
            "open", {"spec": {"kind": "note", "size": 9}}, "organizer.plan")[1])

    def test_bare_object_unconstrained_domain_validated(self):
        # {type: object} without properties is an open domain object
        schema = {"type": "object", "required": ["payload"],
                  "properties": {"payload": {"type": "object"}}}
        registry = ToolRegistry([make_tool(schema=schema)])
        ok, _ = registry.call("open", {"payload": {"anything": {"goes": [1, 2]}}}, "organizer.plan")
        self.assertTrue(ok)

    def test_non_json_result_rejected(self):
        registry = ToolRegistry([make_tool(execute=lambda args, context=None: object())])
        ok, result = registry.call("open", {"ids": ["a"]}, "organizer.plan")
        self.assertFalse(ok)
        self.assertEqual(result, "tool returned a non-JSON result")

    def test_execution_errors_sanitized(self):
        def explode(args, context=None):
            raise RuntimeError("secret-token-123 internal path /home/user")
        registry = ToolRegistry([make_tool(execute=explode)])
        ok, result = registry.call("open", {"ids": ["a"]}, "organizer.plan")
        self.assertFalse(ok)
        self.assertEqual(result, "tool execution failed")
        self.assertNotIn("secret", result)


if __name__ == "__main__":
    unittest.main()
