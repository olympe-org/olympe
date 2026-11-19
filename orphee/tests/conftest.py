import os

# app.config lève une RuntimeError si ces variables manquent — valeurs factices
# pour pouvoir importer le code applicatif sous pytest, sans vraie DB/API.
os.environ.setdefault("DATABASE_URL", "postgres://test:test@localhost/test")
os.environ.setdefault("JWT_SECRET", "test-secret")
