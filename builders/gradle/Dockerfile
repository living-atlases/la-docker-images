# syntax=docker/dockerfile:1.14.0
# Gradle Builder Base Image for Living Atlas
# Based on INBO pattern but adapted for ALA
# Uses Eclipse Temurin (generic, cloud-agnostic)

ARG BUILDPLATFORM=linux/amd64
ARG GRADLE_VERSION=7
ARG JDK_VERSION=11

# CRITICAL: Use -jammy variant (Ubuntu) instead of -corretto (Amazon Linux)
# This makes it cloud-agnostic and avoids AWS dependencies
FROM --platform=${BUILDPLATFORM} gradle:${GRADLE_VERSION}-jdk${JDK_VERSION}-jammy
COPY gradle.properties /home/gradle/.gradle/gradle.properties
COPY init.gradle /home/gradle/.gradle/init.gradle


# Install common build tools
# Docker BuildKit cache is used with --mount=type=cache in RUN commands
# This provides shared caching across builds without needing external volumes
RUN --mount=type=cache,target=/var/lib/apt,sharing=locked \
  apt-get update && \
  apt-get install -y --no-install-recommends \
  rsync \
  curl \
  wget \
  ca-certificates && \
  rm -rf /var/lib/apt/lists/*

# Download OpenTelemetry agent (for runtime images)
RUN mkdir -p /opt/opentelemetry-agent && \
  curl -fL https://github.com/open-telemetry/opentelemetry-java-instrumentation/releases/download/v2.21.0/opentelemetry-javaagent.jar \
  -o /opt/opentelemetry-agent/opentelemetry-javaagent.jar

# Java4Shell (CVE-2026-114938): gradle:7-jdk17-jammy is no longer rebuilt and
# stayed on Temurin 17.0.20.1, and Gradle 7 is the line the JDK 17 Grails builds
# need. Turn off the vulnerable AVX-512 Base64 intrinsic for every JVM the
# builder starts (gradle, its daemon, workers). Only the builder stages see it:
# runtime images start from eclipse-temurin, which is patched.
# JDK_JAVA_OPTIONS, not JAVA_TOOL_OPTIONS: this file also builds
# gradle-builder:jdk8 (pdfgen), and JDK 8 has no such flag, so with
# JAVA_TOOL_OPTIONS no JVM started there (build #351), and it ignores
# IgnoreUnrecognizedVMOptions from that variable. JDK 8 does not read
# JDK_JAVA_OPTIONS; the 9+ launcher does, and gradle starts its daemon and
# workers through it.
ENV JDK_JAVA_OPTIONS=-XX:-UseBASE64Intrinsics

# Working directory for builds
WORKDIR /build

# This is a builder image - used as base for multi-stage builds
