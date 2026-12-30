"""Fake credentials assembled at runtime.

They are split into pieces so the repository itself never contains a string that a secret
scanner (ours or gitleaks) would flag. None of them is a real key.
"""

GITHUB_TOKEN = "gh" + "p_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
AWS_ACCESS_KEY = "AK" + "IA" + "Z7Q4X9W2V8R3T6Y1"
ANTHROPIC_KEY = "sk-" + "ant-" + "api03-" + "Zq9Xw8Vu7Ts6Rq5Po4Nm3Lk2"
PRIVATE_KEY_HEADER = "-----BEGIN " + "RSA PRIVATE" + " KEY-----"
URL_WITH_PASSWORD = "postgres://" + "app:" + "S3cretPass9" + "@db.internal:5432/app"
PASSWORD_ASSIGNMENT = "pass" + "word = " + "hunter2024!"
HIGH_ENTROPY = "q8Zr2" + "LmX0vT9pWc4K" + "s7JbN3yHf6Ue1Ga5Dk"
JWT = "eyJ" + "hbGciOiJIUzI1NiJ9" + ".eyJ" + "zdWIiOiIxMjM0NTY3ODkwIn0" + ".dozjgNryP4J3jVmNHl0w5N"
