# relay-forwarder: static guest-side forwarder for the isolation lane
# (AchaeanFleet #850). Multi-stage build: the Go builder compiles a static
# binary; the final image is scratch — no shell, no runtime dependencies.
# The builder base is digest-pinned (pin-and-verify philosophy).
FROM golang:1.26@sha256:5f240956f965ebed294243ca174e775f8357e25d3a7bce8923d69c0909b08f7f AS build
WORKDIR /src
COPY relay-forwarder/go.mod relay-forwarder/go.sum ./
RUN go mod download
COPY relay-forwarder/ ./
RUN CGO_ENABLED=0 GOOS=linux go build -trimpath -ldflags="-s -w" -o /relay-forwarder .

FROM scratch
COPY --from=build /relay-forwarder /relay-forwarder
USER 65534:65534
ENTRYPOINT ["/relay-forwarder"]
# The image is a binary carrier staged into guests, not a mesh service. The
# healthcheck proves the staged binary executes; it never fires in practice
# because the image is never run as a mesh container.
HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
  CMD ["/relay-forwarder", "-version"]
