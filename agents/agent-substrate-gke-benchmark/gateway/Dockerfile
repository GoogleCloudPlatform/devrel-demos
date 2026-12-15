FROM golang:1.27 AS builder
ENV GOTOOLCHAIN=auto
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY . .
RUN CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -o /out/agent-gateway .

FROM gcr.io/distroless/static-debian12:nonroot
COPY --from=builder /out/agent-gateway /agent-gateway
USER 65532:65532
EXPOSE 8080
ENTRYPOINT ["/agent-gateway"]
