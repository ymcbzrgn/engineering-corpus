# Engineering Corpus in a container: the Linux x86_64 wheel from release.yml, installed with no build
# step, on a slim Python base with git and a pinned Betterleaks for the secret scan. The embedding model
# downloads at first use into the data volume. Build it from the folder that holds the wheel:
#   docker build -f Dockerfile -t engineering-corpus wheel/
# Use:
#   docker run -it --rm -v corpus:/data engineering-corpus demo --data-dir /data/demo
#   docker run -i --rm -v corpus:/data engineering-corpus serve --data-dir /data          (MCP over stdio)
#   docker run --rm -p 127.0.0.1:8765:8765 -v corpus:/data engineering-corpus             (Streamable HTTP at /mcp)
# The HTTP server has no authentication: publish its port on localhost only, or put a proxy with auth in front.
FROM python:3.13-slim-trixie

# The same pin as CI's Betterleaks step (.github/workflows/ci.yml), checked against the release's checksums.txt.
ARG BETTERLEAKS_VERSION=1.9.0
ARG BETTERLEAKS_SHA256=f8b185a39ffcece2a1ca82bf3a4e7435cd81963ffd16b7a9128daf75f35f6de7
# flatbuffers (Apache-2.0, which onnxruntime depends on) ships its wheel with no license file, so the image carries the
# Apache License text beside it, checked against the checksum of apache.org's file.
ARG APACHE_LICENSE_SHA256=cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30

RUN apt-get update \
 && apt-get install -y --no-install-recommends git ca-certificates curl \
 && curl -sSfL -o /tmp/betterleaks.tar.gz \
      "https://github.com/betterleaks/betterleaks/releases/download/v${BETTERLEAKS_VERSION}/betterleaks_${BETTERLEAKS_VERSION}_linux_x64.tar.gz" \
 && echo "${BETTERLEAKS_SHA256}  /tmp/betterleaks.tar.gz" | sha256sum --check \
 && install -d /usr/share/doc/betterleaks \
 && tar -xzf /tmp/betterleaks.tar.gz -C /usr/local/bin betterleaks \
 && tar -xzf /tmp/betterleaks.tar.gz -C /usr/share/doc/betterleaks LICENSE \
 && rm /tmp/betterleaks.tar.gz \
 && curl -sSfL -o /tmp/apache-2.0.txt https://www.apache.org/licenses/LICENSE-2.0.txt \
 && echo "${APACHE_LICENSE_SHA256}  /tmp/apache-2.0.txt" | sha256sum --check \
 && install -d /usr/share/doc/flatbuffers \
 && install -m 0644 /tmp/apache-2.0.txt /usr/share/doc/flatbuffers/LICENSE \
 && rm /tmp/apache-2.0.txt \
 && apt-get purge -y curl \
 && apt-get autoremove -y \
 && rm -rf /var/lib/apt/lists/*

# Wheels only: nothing compiles inside the image.
COPY *.whl /tmp/wheel/
RUN pip install --no-cache-dir --only-binary=:all: /tmp/wheel/*.whl && rm -rf /tmp/wheel

RUN useradd --uid 10000 --create-home corpus && mkdir /data && chown corpus /data
# The MCP Registry reads this label to check that the image belongs to the server it is listed under.
LABEL io.modelcontextprotocol.server.name="com.engineeringcorpus/engineering-corpus"
# The demo prints how to connect an agent; from the host, a docker run line for the image as release.yml pushes it.
ENV ENGINEERING_CORPUS_IMAGE=ghcr.io/ymcbzrgn/engineering-corpus
# Every command's default data folder is the volume, not the home folder inside the container.
ENV ENGINEERING_CORPUS_DATA=/data
USER corpus
WORKDIR /data
VOLUME /data
EXPOSE 8765
ENTRYPOINT ["corpus"]
# The server must listen on every interface to be reachable through -p; the flag says that is on purpose.
# Publish the port on localhost only (-p 127.0.0.1:8765:8765), as the examples above do.
CMD ["serve", "--http", "--host", "0.0.0.0", "--allow-remote-bind", "--port", "8765", "--data-dir", "/data"]
