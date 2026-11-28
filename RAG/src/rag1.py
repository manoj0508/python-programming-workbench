import argparse
import certifi
import os
import shutil
import ssl
import sys
from pathlib import Path
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

RAG_DIR = Path(__file__).resolve().parents[1]

from apiKeys.openAIKeyReader import get_openai_api_key
from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import ChatPromptTemplate
from langchain_openai import ChatOpenAI
from langchain_openai.chat_models.base import OpenAIPermissionDeniedError


def task1(model):
    openai_api_key = get_openai_api_key()
    prompt_template = ChatPromptTemplate.from_messages([
        ("system", "You are a helpful AI Tutor with expertise in Data Science and Artificial Intelligence."),
        ("human", "what is {topic}?"),
    ])
    chat_model = ChatOpenAI(
        model=model,
        openai_api_key=openai_api_key,
    )
    chain = prompt_template | chat_model | StrOutputParser()
    chain.invoke({"topic": "Generative AI"})
    from langchain_community.document_loaders import TextLoader
    subtitle_path = RAG_DIR / "data" / "subtitles" / "Friends_2x04.srt"
    loader = TextLoader(str(subtitle_path))
    data = loader.load()
    print(data)

    from langchain_community.document_loaders import DirectoryLoader
    subtitle_directory = RAG_DIR / "data" / "subtitles"
    loader = DirectoryLoader(
        str(subtitle_directory),
        glob="*.srt",
        show_progress=True,
        loader_cls=TextLoader,
    )
    data = loader.load()
    #print(data[0])

    # CSV LOADER 
    from langchain_community.document_loaders import CSVLoader
    movies_csv = RAG_DIR / "data" / "csv_data" / "movies_data.csv"
    loader = CSVLoader(file_path=str(movies_csv))
    data = loader.load()
    #print(data[0])
   # load_json()
    load_pdf()



def load_json():
    from langchain_community.document_loaders import JSONLoader
    loader = JSONLoader(file_path=str(RAG_DIR / "data" / "chat_data.json"), jq_schema='.', text_content=False)
    data = loader.load()
    print(data)


def certificate_context():
    context = ssl.create_default_context(cafile=certifi.where())
    ca_file = os.environ.get("SSL_CERT_FILE")
    ca_dir = os.environ.get("SSL_CERT_DIR")
    if ca_file or ca_dir:
        context.load_verify_locations(cafile=ca_file, capath=ca_dir)
    return context


def download_pdf(url, destination):
    pdf_path = Path(destination)
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    with urlopen(url, context=certificate_context(), timeout=30) as response:
        with pdf_path.open("wb") as output:
            shutil.copyfileobj(response, output)
    return pdf_path


def load_pdf():
    url = "https://arxiv.org/pdf/2103.15348"
    from langchain_community.document_loaders import PyMuPDFLoader
    pdf_path = download_pdf(url, RAG_DIR / "layoutparser_paper.pdf")
    loader = PyMuPDFLoader(str(pdf_path))
    data = loader.load()
    print("pdf data downloaded and loaded")
    print(data)



def main(argv=None):
    parser = argparse.ArgumentParser(description="Ask the RAG tutorial question.")
    parser.add_argument(
        "--model",
        default=os.environ.get("OPENAI_MODEL", "gpt-4o-mini"),
        help="OpenAI model enabled for the API key's project "
             "(default: OPENAI_MODEL or gpt-4.1-mini)",
    )
    args = parser.parse_args(argv)
    try:
        print(task1(args.model))
    except OpenAIPermissionDeniedError:
        print(
            "OpenAI denied access to model {!r}. Choose a model enabled for "
            "the project associated with your API key, then retry with "
            "--model or set OPENAI_MODEL.".format(args.model),
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
