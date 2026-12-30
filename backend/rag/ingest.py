from pathlib import Path
import hashlib
import json

from langchain_core.documents import Document
from langchain_text_splitters import RecursiveCharacterTextSplitter

BASE_DIR = Path(__file__).resolve().parents[2]
DOCUMENTS_DIR = BASE_DIR / "data" / "documents"
CHROMA_PATH = BASE_DIR / "data" / "chroma_db_onnx"
COLLECTION_NAME = "sentinelai_docs"
MANIFEST_PATH = CHROMA_PATH / "index_manifest.json"

INDEX_SCHEMA_VERSION = 1
EMBEDDING_MODEL_ID = "ONNXMiniLM_L6_V2:CPUExecutionProvider"
CHUNK_SIZE = 700
CHUNK_OVERLAP = 120


def _compute_chunk_ids(chunks):
    return [
        hashlib.sha256(
            f"{INDEX_SCHEMA_VERSION}:{EMBEDDING_MODEL_ID}:{CHUNK_SIZE}:{CHUNK_OVERLAP}:"
            f"{chunk.metadata['source']}:{i}:{chunk.page_content}".encode()
        ).hexdigest()
        for i, chunk in enumerate(chunks)
    ]


def _build_manifest(chunk_ids):
    return {
        "schema_version": INDEX_SCHEMA_VERSION,
        "embedding_model": EMBEDDING_MODEL_ID,
        "chunk_size": CHUNK_SIZE,
        "chunk_overlap": CHUNK_OVERLAP,
        "chunk_ids": sorted(chunk_ids),
    }


def _load_manifest():
    if not MANIFEST_PATH.exists():
        return None
    try:
        data = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _save_manifest(manifest):
    CHROMA_PATH.mkdir(parents=True, exist_ok=True)
    tmp_path = MANIFEST_PATH.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
    tmp_path.replace(MANIFEST_PATH)


def _index_is_valid(expected_manifest):
    if not CHROMA_PATH.exists():
        return False

    existing_manifest = _load_manifest()
    if existing_manifest != expected_manifest:
        return False

    try:
        import chromadb

        client = chromadb.PersistentClient(path=str(CHROMA_PATH))
        collection = client.get_collection(name=COLLECTION_NAME)
        existing_ids = collection.get(include=[])["ids"]
        return set(existing_ids) == set(expected_manifest["chunk_ids"])
    except Exception:
        return False


def main():
    files = sorted(DOCUMENTS_DIR.glob("*.txt"))

    if not files:
        print("No documents found!")
        return

    documents = []

    for file in files:
        content = file.read_text(encoding="utf-8").strip()

        if content:
            documents.append(
                Document(
                    page_content=content,
                    metadata={"source": file.name}
                )
            )

    splitter = RecursiveCharacterTextSplitter(
        chunk_size=CHUNK_SIZE,
        chunk_overlap=CHUNK_OVERLAP
    )

    chunks = splitter.split_documents(documents)
    ids = _compute_chunk_ids(chunks)
    expected_manifest = _build_manifest(ids)

    # Fast cold-start check: validate model identity, chunk config, schema, and IDs.
    if _index_is_valid(expected_manifest):
        print(
            f"RAG knowledge base already up to date "
            f"({len(documents)} documents, {len(chunks)} chunks)."
        )
        return

    from langchain_chroma import Chroma
    from backend.rag.embeddings import LightweightEmbeddings

    embeddings = LightweightEmbeddings()

    vectorstore = Chroma(
        collection_name=COLLECTION_NAME,
        embedding_function=embeddings,
        persist_directory=str(CHROMA_PATH)
    )

    # Remove stale or orphan chunks so removed docs, old model vectors, or
    # changed chunk configurations cannot remain in the collection.
    existing_all = vectorstore.get(include=[])
    if existing_all["ids"]:
        vectorstore.delete(ids=existing_all["ids"])

    if chunks:
        vectorstore.add_documents(chunks, ids=ids)

    _save_manifest(expected_manifest)

    print(f"Documents loaded: {len(documents)}")
    print(f"Chunks stored: {len(chunks)}")
    print("RAG knowledge base updated successfully!")


if __name__ == "__main__":
    main()
