from django.test import SimpleTestCase, override_settings


class OpenAPITests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        response = cls.client_class().get("/api/schema/", HTTP_ACCEPT="application/vnd.oai.openapi+json")
        cls.schema = response.json() if response.status_code == 200 else None

    def test_all_ten_operations_have_the_expected_http_statuses(self):
        expected = {
            "/api/junctions": {"get": {"200"}, "post": {"201", "400", "409", "415"}},
            "/api/junctions/{junction_id}": {"get": {"200", "404"}},
            "/api/junctions/{junction_id}/commands": {
                "post": {"202", "400", "404", "409", "415"},
            },
            "/api/junctions/{junction_id}/history": {"get": {"200", "404"}},
            "/api/junctions/{junction_id}/recovery": {"post": {"202", "403", "404", "409"}},
            "/api/junctions/{junction_id}/controller/status": {
                "get": {"200", "404"}, "post": {"200", "400", "403", "404", "409", "415"},
            },
            "/api/controller/ack": {"post": {"202", "400", "403", "404", "409", "415"}},
            "/api/telemetry/events": {"post": {"200", "201", "400", "404", "409", "415"}},
        }
        self.assertIsNotNone(self.schema)
        paths = self.schema["paths"]
        self.assertEqual(set(paths), set(expected))
        for path, methods in expected.items():
            self.assertEqual(set(paths[path]), set(methods))
            for method, codes in methods.items():
                with self.subTest(path=path, method=method):
                    responses = paths[path][method]["responses"]
                    self.assertEqual(set(responses), codes | {"406", "503"})
                    self.assertIn("Retry-After", responses["503"]["headers"])

    def test_authentication_is_scoped_to_protected_operations(self):
        paths = self.schema["paths"]
        self.assertEqual(self.schema["components"]["securitySchemes"]["operatorBearer"], {
            "type": "http", "scheme": "bearer",
        })
        protected = {
            ("/api/junctions/{junction_id}/controller/status", "post"),
            ("/api/junctions/{junction_id}/recovery", "post"),
        }
        for path, methods in paths.items():
            for method, operation in methods.items():
                with self.subTest(path=path, method=method):
                    expected = [{}]
                    if (path, method) in protected:
                        expected = [{"operatorBearer": []}]
                    elif path == "/api/controller/ack":
                        expected = [{"operatorBearer": []}, {}]
                    self.assertEqual(operation.get("security", [{}]), expected)

    def test_empty_bodies_and_structured_responses_are_accurate(self):
        paths = self.schema["paths"]
        for path in ("/api/junctions/{junction_id}/commands", "/api/controller/ack"):
            self.assertNotIn("content", paths[path]["post"]["responses"]["202"])
        recovery = paths["/api/junctions/{junction_id}/recovery"]["post"]
        self.assertNotIn("requestBody", recovery)
        self.assertIn("content", recovery["responses"]["202"])
        history = paths["/api/junctions/{junction_id}/history"]["get"]
        self.assertEqual(
            {parameter["name"] for parameter in history["parameters"] if parameter["in"] == "query"},
            {"event_type", "direction", "mode", "phase"},
        )
        schemas = self.schema["components"]["schemas"]
        self.assertTrue(schemas["JunctionSnapshot"]["properties"]["actual_signals"]["nullable"])
        self.assertTrue(schemas["JunctionSnapshot"]["properties"]["pending_command"]["nullable"])
        self.assertEqual(len(schemas["OperatorCommand"]["oneOf"]), 2)

    @override_settings(INTERLOCK_OPERATOR_TOKEN="schema-test-token-must-not-appear")
    def test_swagger_loads_and_never_embeds_the_token(self):
        docs = self.client.get("/api/docs/")
        self.assertContains(docs, "SwaggerUIBundle")
        self.assertContains(docs, "/api/schema/")
        schema = self.client.get("/api/schema/")
        self.assertNotContains(docs, "schema-test-token-must-not-appear")
        self.assertNotContains(schema, "schema-test-token-must-not-appear")
