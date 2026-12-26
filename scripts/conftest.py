import os

os.environ.update(
    {
        "TATTVA_ENV": "test",
        "EMBEDDING_BACKEND": "hashing",
        "EMBEDDING_MODEL": "hashing-384",
        "VECTOR_BACKEND": "numpy",
    }
)