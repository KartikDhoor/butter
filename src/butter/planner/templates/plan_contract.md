Return one JSON object and nothing else. No markdown fence, no prose.
Shape:
{"task": "<one line>", "context_notes": "<at most 200 tokens>", "units": [{"id": "u1", "type": "code|test|review", "files": ["relative/path.py"], "description": "<edit in the imperative, max 600 chars>", "depends_on": ["u1"]}]}

Example json answer:
{"task": "Add a status field to the user model", "context_notes": "Model in models.py; callers in routes.py; tests in tests/test_models.py", "units": [{"id": "u1", "type": "code", "files": ["models.py"], "description": "Add status: str = 'active' to the User dataclass.", "depends_on": []}, {"id": "u2", "type": "code", "files": ["routes.py"], "description": "Pass status='active' when creating a User in create_user().", "depends_on": ["u1"]}, {"id": "u3", "type": "test", "files": ["tests/test_models.py"], "description": "Add a test that a new User has status 'active'.", "depends_on": ["u1"]}]}
