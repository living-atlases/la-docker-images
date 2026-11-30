#!/usr/bin/env python3
"""Living Atlas Docker Image Builder.

This script automates the creation of Docker images for Living Atlas components.
It supports building from Nexus artifacts (default) or source code (git), handles
dynamic Java version selection based on component versions, and integrates with
Jenkins CI/CD pipelines.

Usage:
  build.py --service=<name>... [--skip-service=<name>...] [options]
  build.py --all [--skip-service=<name>...] [options]
  build.py --from-file=<file> [--skip-service=<name>...] [options]
  build.py -h | --help
  build.py --version

Examples:
  # Build a single service using Nexus artifact (default)
  ./build.py --service=collectory --tag=2.3.1

  # Build multiple services
  ./build.py --service=collectory --service=ala-hub --tag=latest

  # Build from source code (git branch)
  ./build.py --service=collectory --build-method=repo-branch --branch=my-feature

  # Build with dynamic dependency resolution from a local file
  ./build.py --service=image-service --dependencies=./local-deps.yaml

  # Dry run to see generated Dockerfiles without building
  ./build.py --all --dry-run

Options:
  --service=<name>        Service(s) to build. Can be specified multiple times.
  --skip-service=<name>   Service(s) to skip. Can be specified multiple times.
  --all                   Build all services defined in services-definition.yml.
  --from-file=<file>      Build services listed in a JSON/YAML file.

  # Version Selection
  --tag=<tag>             Force a specific version/tag for the build.
                          If not specified, defaults to 'latest' or 'develop'.
  --list-tags=<tags>      Build exactly these versions, comma-separated
                          (e.g. 1.3,1.4,1.5). Where --n-tags can only take the N
                          newest, this reaches an old version without rebuilding
                          everything above it. Does not move the `latest` tag.
                          NOTE: continuation lines here must not start with a
                          dash -- docopt reads any such line as a new option.
  --n-tags=<n>            Build the last N versions from Nexus [default: 1].

  # Build Configuration
  --java-version=<ver>    Override Java version (8, 11, 17, 21).
                          Default: Auto-detected from dependencies.yaml.
  --java-base=<image>     Override base Java image (e.g. eclipse-temurin).
  --build-method=<method> Build method:
                            nexus:       Download WAR/JAR from Nexus (Default)
                            repo-branch: Clone git repo and build from branch
                            repo-tag:    Clone git repo and build from tag
                            url:         Download artifact from direct URL
  --registry=<reg>        Docker registry to push to [default: livingatlases].
  --repo=<url>            Override git repository URL.
  --branch=<branch>       Override git branch (for repo-branch method).
  --commit=<commit>       Override git commit (for repo-branch method).

  # Actions
  --push                  Push images to registry after successful build.
  --dry-run               Generate Dockerfiles in build/ directory but do NOT build images.
  --check                 Only check Nexus URLs and Java versions without building or generating files.
  --no-cache              Do not use Docker cache when building.
  --pull                  Always attempt to pull a newer version of the image.
  --update-metadata       Force update of Nexus metadata (ignore cache).
  --build-builders        Force rebuilding of base builder images (gradle/maven).
  --strict                Abort on the first version that cannot be built.
                          Default is to skip historical versions and keep going,
                          failing only if the newest version of a service fails.

  # Configuration Files
  --config=<file>         Path to local build config overrides [default: build-config.yml].
  --defs=<file>           Path to service definitions [default: services-definition.yml].
  --dependencies=<url>    URL or path to dependencies.yaml for Java version resolution.
                          [default: https://raw.githubusercontent.com/living-atlases/la-toolkit-backend/master/assets/dependencies.yaml]

  -h --help               Show this help message.
  --version               Show version.

"""

import os
import sys
import yaml
from packaging import version as pkg_version
import json
import shutil
import subprocess
from docopt import docopt
from string import Template
import urllib.request
import urllib.error
import xml.etree.ElementTree as ET

# Add scripts dir to path to import deps_utils
sys.path.append(os.path.join(os.path.dirname(__file__), "scripts"))
try:
    import deps_utils
except ImportError:
    deps_utils = None

import artifact_resolver
import git_versions
from concurrent.futures import ThreadPoolExecutor

# Nexus is on the other side of the world, so each resolution is latency-bound
# rather than CPU-bound: ~9s serial, and there are ~214 of them at --n-tags=10.
# Kept modest on purpose -- a sustained 16-way fan-out made Nexus return short
# reads on the larger artifacts, which the resolver then had to retry.
ARTIFACT_RESOLVE_WORKERS = 8

# Runtime base images already pulled in this process.
_PULLED_BASE_IMAGES = set()

# Determine script location to resolve relative paths correctly
SCRIPT_DIR = os.path.dirname(os.path.realpath(__file__))

# Constants
import hashlib

DEFAULT_REGISTRY = "livingatlases"
DEFAULT_DEPENDENCIES_URL = "https://raw.githubusercontent.com/living-atlases/la-toolkit-backend/master/assets/dependencies.yaml"
# Defaults if not found in dependencies
DEFAULT_JAVA_VERSION = "11"
# Maven line of builders/maven (its ARG MAVEN_VERSION default must match).
# Docker Hub stops rebuilding a line when the next one ships: 3.9 stayed on
# Temurin 17.0.20.1, vulnerable to Java4Shell (CVE-2026-114938).
MAVEN_BUILDER_VERSION = "3.10"
BUILD_DIR_BASE = os.path.join(SCRIPT_DIR, "build")
# Written at the end of a run, read by the Jenkinsfile's Image Tests stage:
# one "service<TAB>version<TAB>java_version" line per image this run built.
# The Java version is there because run-container-tests.sh checks the shape of
# a Java service (non-root USER, EXPOSE, /data); a data container like i18n
# would fail checks that do not apply to it.
BUILT_IMAGES_FILE = "built-images.tsv"
TEMPLATES_DIR = os.path.join(SCRIPT_DIR, "templates")
SERVICES_DIR = os.path.join(SCRIPT_DIR, "services")
BUILDERS_DIR = os.path.join(SCRIPT_DIR, "builders")


def ensure_builders(
    registry, java_version, tool, force_rebuild=False, pull=False, dry_run=False
):
    """
    Ensure the required builder image exists locally.
    If not, build it from the builders/ directory.
    Note: Builders are kept LOCAL-ONLY and not prefixed with registry.
    """
    if str(java_version).lower() == "none":
        return

    image_name = f"{tool}-builder:jdk{java_version}"

    # Check if image exists locally
    try:
        if not force_rebuild and not pull:
            subprocess.check_call(
                ["docker", "image", "inspect", image_name],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return
    except subprocess.CalledProcessError:
        pass  # Not found or forced

    gradle_version = "8" if str(java_version) == "21" else "7"

    # If using pull, we pull the EXTERNAL BASE image of the builder
    if pull:
        base_image = ""
        if tool == "gradle":
            # From builders/gradle/Dockerfile: gradle:${GRADLE_VERSION}-jdk${JDK_VERSION}-jammy
            base_image = "gradle:{}-jdk{}-jammy".format(gradle_version, java_version)
        elif tool == "maven":
            # From builders/maven/Dockerfile: maven:${MAVEN_VERSION}-eclipse-temurin-${JDK_VERSION}
            base_image = "maven:{}-eclipse-temurin-{}".format(MAVEN_BUILDER_VERSION, java_version)

        if base_image:
            if dry_run:
                print(
                    f"   [Dry Run] Would pull external base image for builder: {base_image}"
                )
            else:
                print(f"   📡 Pulling external base image for builder: {base_image}...")
                try:
                    subprocess.check_call(
                        ["docker", "pull", base_image],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                except subprocess.CalledProcessError:
                    print(
                        f"   ⚠️  Warning: Failed to pull base image {base_image}. Build might use local cache."
                    )

    if dry_run:
        print(f"   [Dry Run] Would build builder image: {image_name}")
        return

    print(f"   🔨 Building builder image: {image_name}...")

    builder_path = os.path.join(BUILDERS_DIR, tool)
    if not os.path.exists(builder_path):
        print(
            f"   ⚠️  Warning: Builder path {builder_path} not found. Cannot build {image_name}."
        )
        return

    cmd = [
        "docker",
        "build",
        "-t",
        image_name,
        "--build-arg",
        f"JDK_VERSION={java_version}",
        ".",
    ]

    # Specific versions for builders if needed
    if tool == "gradle":
        cmd.extend(["--build-arg", f"GRADLE_VERSION={gradle_version}"])
    elif tool == "maven":
        cmd.extend(["--build-arg", f"MAVEN_VERSION={MAVEN_BUILDER_VERSION}"])

    try:
        subprocess.check_call(cmd, cwd=builder_path)
        print(f"   ✅ Builder image {image_name} built successfully.")
    except subprocess.CalledProcessError as e:
        print(f"   ❌ Failed to build builder image {image_name}")
        sys.exit(1)


def load_config(config_file, defs_file):
    """Load and merge configuration"""
    # Resolve paths relative to script if they are relative
    # But user might pass absolute paths or paths relative to CWD.
    # Default values should be relative to SCRIPT_DIR

    if not os.path.isabs(defs_file) and defs_file == "services-definition.yml":
        defs_file = os.path.join(SCRIPT_DIR, defs_file)

    if not os.path.exists(defs_file):
        print(f"Error: Services definition file not found: {defs_file}")
        sys.exit(1)

    with open(defs_file, "r") as f:
        defs = yaml.safe_load(f)

    config = {"services": {}}

    if not os.path.isabs(config_file) and config_file == "build-config.yml":
        config_file = os.path.join(SCRIPT_DIR, config_file)

    if os.path.exists(config_file):
        with open(config_file, "r") as f:
            user_config = yaml.safe_load(f) or {}
            config.update(user_config)

    # Merge definitions into config (user config takes precedence)
    merged_services = defs.get("services", {}).copy()

    # Update with overrides from build-config
    if "services" in config and config["services"]:
        for name, overrides in config["services"].items():
            if name in merged_services:
                merged_services[name].update(overrides)
            else:
                merged_services[name] = overrides

    return {
        "global_defaults": config.get("global_defaults", {}),
        "services": merged_services,
    }


def get_service_config(service_name, config, args):
    """Resolve final configuration for a service"""
    if service_name not in config["services"]:
        print(f"Error: Service '{service_name}' not defined")
        sys.exit(1)

    svc = config["services"][service_name].copy()
    defaults = config["global_defaults"]

    # 1. Defaults
    final_config = {
        "registry": defaults.get("registry", DEFAULT_REGISTRY),
        #'java_version': defaults.get('java_version', DEFAULT_JAVA_VERSION), # Now determined dynamically
        "build_method": defaults.get("build_method", "nexus"),
        "push": False,
    }

    # 2. Service config
    final_config.update(svc)

    # 3. CLI arguments overrides
    if args["--tag"]:
        final_config["version"] = args["--tag"]
    if args["--registry"]:
        final_config["registry"] = args["--registry"]
    if args["--build-method"]:
        final_config["build_method"] = args["--build-method"]
    if args["--java-version"]:
        final_config["java_version"] = args["--java-version"]
    if args["--java-base"]:
        final_config["java_base_image"] = args["--java-base"]
    if args["--repo"]:
        final_config["repository"] = args["--repo"]
    if args["--branch"]:
        final_config["branch"] = args["--branch"]
    if args["--commit"]:
        final_config["commit"] = args["--commit"]
    if args["--push"]:
        final_config["push"] = True
    if args["--pull"]:
        final_config["pull"] = True

    return final_config


def check_nexus_url(service_name, config):
    """
    Check if the Nexus URL for the artifact is reachable.
    Replicates logic from download-artifact.sh.
    """
    artifact = config.get("artifacts", service_name)
    version = config.get("version", "latest")
    classifier = config.get("classifier", "")
    extension = config.get("extension", "war")

    # Determine repository
    nexus_repo = "releases"
    if "SNAPSHOT" in version:
        nexus_repo = "snapshots"

    # Construct artifact name
    # artifact-version[-classifier].extension
    artifact_name = f"{artifact}-{version}"
    if classifier:
        artifact_name += f"-{classifier}"
    full_artifact_name = f"{artifact_name}.{extension}"

    # Construct URL
    # https://nexus.ala.org.au/repository/{nexus_repo}/au/org/ala/{ARTIFACT}/{VERSION}/{full_artifact_name}
    nexus_base_url = f"https://nexus.ala.org.au/repository/{nexus_repo}"
    nexus_url = f"{nexus_base_url}/au/org/ala/{artifact}/{version}/{full_artifact_name}"

    try:
        req = urllib.request.Request(nexus_url, method="HEAD")
        # Add a timeout to avoid hanging
        with urllib.request.urlopen(req, timeout=10) as response:
            if response.status == 200:
                return True, nexus_url
            else:
                return False, nexus_url
    except (urllib.error.URLError, Exception):
        return False, nexus_url


import hashlib
import time
from pathlib import Path

# Metadata Cache Configuration
METADATA_CACHE_DIR = Path.home() / ".cache" / "la-docker-images" / "metadata"
TAGS_CACHE_DIR = Path.home() / ".cache" / "la-docker-images" / "tags"
CACHE_DURATION_SECONDS = 24 * 60 * 60  # 24 hours


def get_cached_metadata(url):
    """
    Retrieve metadata from cache if valid.
    """
    if not METADATA_CACHE_DIR.exists():
        return None

    # Generate filename from URL hash
    filename = hashlib.md5(url.encode("utf-8")).hexdigest() + ".xml"
    cache_file = METADATA_CACHE_DIR / filename

    if not cache_file.exists():
        return None

    # Check file age
    file_age = time.time() - cache_file.stat().st_mtime
    if file_age > CACHE_DURATION_SECONDS:
        return None

    try:
        with open(cache_file, "r") as f:
            # Check if file is empty
            content = f.read()
            if not content:
                return None
            return content
    except Exception as e:
        print(f"   ⚠️  Warning: Could not load cache: {e}")
        return None


def save_cached_metadata(url, content):
    """
    Save metadata to cache.
    """
    try:
        METADATA_CACHE_DIR.mkdir(parents=True, exist_ok=True)

        # Generate filename from URL hash
        filename = hashlib.md5(url.encode("utf-8")).hexdigest() + ".xml"
        cache_file = METADATA_CACHE_DIR / filename

        with open(cache_file, "w") as f:
            f.write(content)
    except Exception as e:
        print(f"   ⚠️  Warning: Could not save to cache: {e}")


def resolve_artifacts(build_list):
    """Fill in each task's real classifier/extension for its own version.

    services-definition.yml declares them once per service, but the packaging has
    changed over time: 26 of the 214 (service, version) pairs at --n-tags=10 do
    not match what is declared, which is what aborted build #213. Both the Nexus
    URL check and the Dockerfile's download step read these keys, so resolving
    once here fixes both.

    Returns (resolved_tasks, dropped), where dropped lists the pairs that publish
    nothing `java -jar` can start.
    """
    pending = [
        (name, conf)
        for name, conf in build_list
        if conf.get("build_method") == "nexus"
    ]
    if not pending:
        return build_list, []

    print(f"\n🔎 Resolving artifacts for {len(pending)} version(s)...")

    def resolve(task):
        name, conf = task
        try:
            choice = artifact_resolver.resolve_artifact(
                conf.get("artifacts", name),
                conf.get("version"),
                conf.get("classifier", ""),
                conf.get("extension", "war"),
                group_id=conf.get("group_id", artifact_resolver.DEFAULT_GROUP_ID),
                preference=conf.get("artifact_preference"),
            )
            return task, choice, None
        except artifact_resolver.TransientResolveError as exc:
            return task, None, str(exc)

    with ThreadPoolExecutor(max_workers=ARTIFACT_RESOLVE_WORKERS) as pool:
        results = list(pool.map(resolve, pending))

    dropped = []
    for (name, conf), choice, error in results:
        version = conf.get("version")
        declared = f"{conf.get('classifier', '')}:{conf.get('extension', 'war')}"

        if error:
            dropped.append(
                {"name": name, "version": version, "reason": f"Nexus unreachable ({error})",
                 "is_newest": conf.get("is_newest", True)}
            )
            continue

        if choice is None:
            dropped.append(
                {"name": name, "version": version,
                 "reason": "no artifact with a Main-Class, nothing to run",
                 "is_newest": conf.get("is_newest", True)}
            )
            continue

        conf["classifier"] = choice["classifier"]
        conf["extension"] = choice["extension"]

        # Only report the ones that move, or the log is 214 identical lines.
        resolved = f"{choice['classifier']}:{choice['extension']}"
        if resolved != declared:
            print(
                f"   🔀 {name} ({version}): {declared} → {resolved} "
                f"(published: {', '.join(choice['candidates'])})"
            )

    dropped_keys = {(d["name"], d["version"]) for d in dropped}
    kept = [
        (name, conf)
        for name, conf in build_list
        if (name, conf.get("version")) not in dropped_keys
    ]
    return kept, dropped


def get_nexus_versions(service_name, config, n=1, update_metadata=False):
    """Fetch last N versions from Nexus metadata"""
    artifact = config.get("artifacts", service_name)
    # Default to releases for metadata search
    nexus_base = "https://nexus.ala.org.au/repository/releases"
    url = f"{nexus_base}/au/org/ala/{artifact}/maven-metadata.xml"

    xml_content = None
    from_cache = False

    if not update_metadata:
        xml_content = get_cached_metadata(url)
        if xml_content:
            from_cache = True
            # print(f"   📦 Using cached metadata for {service_name}")

    if not xml_content:
        print(f"   🔎 Fetching metadata for {service_name}: {url}")
        try:
            with urllib.request.urlopen(url) as response:
                if response.status != 200:
                    print(f"   ⚠️  Failed to fetch metadata for {service_name}")
                    return []
                xml_content = response.read().decode("utf-8")
                save_cached_metadata(url, xml_content)
        except Exception as e:
            print(f"   ⚠️  Error fetching metadata for {service_name}: {e}")
            return []
    else:
        print(f"   📦 Using cached metadata for {service_name}")

    try:
        root = ET.fromstring(xml_content)
        # <versioning><versions><version>...</version></versions></versioning>
        versions = [v.text for v in root.findall(".//version")]

        return artifact_resolver.sort_release_versions(versions)[-n:]

    except Exception as e:
        print(f"   ⚠️  Error parsing metadata for {service_name}: {e}")
        return []


def get_github_tags(service_name, config, n=1):
    """
    Fetch tags from GitHub API
    Wrapper to get Clean Version -> Original Tag mapping
    """
    repo_url = config.get("repository", "")
    if "github.com" not in repo_url:
        print(f"   ⚠️  Not a GitHub URL: {repo_url}")
        return []

    # Extract clean owner/repo
    # e.g. https://github.com/gbif/pipelines.git -> gbif/pipelines
    try:
        path = repo_url.split("github.com/")[-1]
        if path.endswith(".git"):
            path = path[:-4]
        owner_repo = path.strip("/")
    except IndexError:
        print(f"   ⚠️  Could not parse GitHub URL: {repo_url}")
        return []

    api_url = f"https://api.github.com/repos/{owner_repo}/tags"

    # Check cache
    json_content = None
    cache_file = TAGS_CACHE_DIR / (
        hashlib.md5(api_url.encode("utf-8")).hexdigest() + ".json"
    )

    if TAGS_CACHE_DIR.exists() and cache_file.exists():
        file_age = time.time() - cache_file.stat().st_mtime
        if file_age <= CACHE_DURATION_SECONDS:
            try:
                with open(cache_file, "r") as f:
                    json_content = json.load(f)
                # print(f"   📦 Using cached tags for {service_name}")
            except Exception:
                pass

    if not json_content:
        print(f"   🔎 Fetching tags from GitHub for {service_name}: {api_url}")
        try:
            req = urllib.request.Request(api_url)
            # Add User-Agent to avoid generic blocking
            req.add_header("User-Agent", "python-urllib")
            with urllib.request.urlopen(req) as response:
                if response.status == 200:
                    data = response.read()
                    json_content = json.loads(data)

                    # Save to cache
                    TAGS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
                    with open(cache_file, "w") as f:
                        f.write(data.decode("utf-8"))  # Save raw string
                else:
                    print(f"   ⚠️  Failed to fetch tags: HTTP {response.status}")
                    return []
        except Exception as e:
            print(f"   ⚠️  Error fetching GitHub tags: {e}")
            return []

    if not json_content:
        return []

    # Process tags
    # Return list of (clean_version, original_tag)
    results = []

    for item in json_content:
        tag_name = item.get("name")
        if not tag_name:
            continue

        clean_version = tag_name

        # Specific logic for pipelines
        if tag_name.startswith("pipelines-parent-"):
            clean_version = tag_name.replace("pipelines-parent-", "")

        results.append((clean_version, tag_name))

    # Sort
    # Try semver sort
    try:
        results.sort(key=lambda x: pkg_version.parse(x[0]))
    except Exception:
        results.sort(key=lambda x: x[0])

    return results[-n:]


def plan_versions(name, svc_conf, nexus_versions, n, dependencies=None):
    """Pick the last `n` versions of a service across Nexus and upstream git tags.

    Nexus is the source of truth for what ALA published, but some releases are
    only tagged on GitHub (alerts 6.2.1). Tags strictly newer than the newest
    Nexus release are added to the candidates and built from source.

    A git-only version needs a Java version: dependencies.yaml may not know it
    (its `>= 2.0.0` rule says Java 11 for alerts, which also matches 6.2.1), so
    the sources are read and the higher of the two wins. One that cannot be
    resolved is left out with a warning instead of aborting the whole run;
    Nexus' newest then keeps `latest`.

    `git_releases: false` in services-definition.yml turns this off per service.

    Returns dicts {version, tag, source, java_version} oldest first.
    """
    git_only = []
    repo = svc_conf.get("repository", "")
    if svc_conf.get("git_releases", True) and "github.com" in repo:
        try:
            tags = git_versions.list_remote_tags(repo)
            git_only = git_versions.git_only_releases(tags, nexus_versions)
        except Exception as e:
            print(f"   ⚠️  Could not list git tags for {name}: {e}")

    java_for = {}
    usable = []
    # Newest first, stopping once n are usable: the older ones would be cut by
    # select_versions anyway, and each costs three HTTP fetches.
    for version, tag in reversed(git_only):
        if len(usable) >= n:
            break
        java = svc_conf.get("java_version")
        if not java:
            from_deps = (
                deps_utils.determine_java_version(name, version, dependencies)
                if deps_utils and dependencies
                else None
            )
            files = git_versions.fetch_build_files(repo, tag)
            if not files:
                # dependencies.yaml alone is exactly what gets this wrong (alerts
                # 6.x), so with no sources to check it against, don't guess.
                print(
                    f"   ⚠️  {name} {version} is only a git tag and its build files "
                    "could not be read: leaving it out"
                )
                continue
            inferred = git_versions.infer_java_version(files)
            java, overridden = git_versions.resolve_java_version(from_deps, inferred)
            if overridden:
                print(
                    f"   ⚠️  {name} {version}: Java {java} from the build files, "
                    f"dependencies.yaml says {from_deps}"
                )
        if not java:
            print(
                f"   ⚠️  {name} {version} is only a git tag and its Java version "
                "cannot be determined: leaving it out"
            )
            continue
        java_for[version] = java
        usable.append((version, tag))
        print(f"   🆕 {name} {version}: tag {tag} is not in Nexus, building from source (Java {java})")

    selection = git_versions.select_versions(nexus_versions, usable, n)
    for item in selection:
        item["java_version"] = java_for.get(item["version"])
    return selection


def derived_jdk_steps(config):
    """Dockerfile lines that swap a derived image's JDK for the one in jdk_image.

    For upstream images that ship a vulnerable JDK with no fixed release yet (GeoServer
    2.28.6 with Temurin 21.0.12.1, Java4Shell). Empty when jdk_image is not set.
    """
    jdk_image = config.get("jdk_image")
    if not jdk_image:
        return ""
    jdk_dir = "/opt/java/openjdk"
    return (
        f"# JDK from {jdk_image} instead of the base's (jdk_image in services-definition.yml)\n"
        f"RUN rm -rf {jdk_dir}\n"
        f"COPY --from={jdk_image} {jdk_dir} {jdk_dir}\n"
    )


def generate_dockerfile(service_name, config, build_path):
    """Generate Dockerfile from template"""

    # Check for custom Dockerfile first
    custom_dockerfile = os.path.join(SERVICES_DIR, service_name, "Dockerfile")
    template_content = ""

    if os.path.exists(custom_dockerfile):
        print(f"   ℹ️  Using custom Dockerfile from {custom_dockerfile}")
        with open(custom_dockerfile, "r") as f:
            template_content = f.read()
    else:
        # Use generic template
        build_tool = config.get("build_tool", "gradle")
        if config.get("build_method") == "derived":
            build_tool = "derived"
        template_file = os.path.join(TEMPLATES_DIR, f"Dockerfile.{build_tool}.tmpl")
        if not os.path.exists(template_file):
            print(f"Error: Template not found: {template_file}")
            sys.exit(1)

        with open(template_file, "r") as f:
            template_content = f.read()

    # Prepare variables for substitution
    java_opts = config.get("java_opts", "")

    # 1. Add memory defaults if not explicitly provided
    # Replicating Legacy: tomcat_java_opts | default('-Xmx2g -Xms2g -Xss512k -Djava.awt.headless=true')
    memory_patterns = ["-Xmx", "-Xms", "-Xss"]
    if not any(pattern in java_opts for pattern in memory_patterns):
        java_opts = (
            f"-Xmx2g -Xms2g -Xss512k -Djava.awt.headless=true {java_opts}".strip()
        )

    # 2. Add extra_params (-Dkey=value)
    if "extra_params" in config:
        extra_flags = []
        for param in config["extra_params"]:
            if isinstance(param, dict):
                key = param.get("key")
                value = param.get("value")
                if key and value:
                    extra_flags.append(f"-D{key}={value}")

        if extra_flags:
            java_opts += " " + " ".join(extra_flags)

    # 3. Handle Logging Config if specified
    log_config_filename = config.get("log_config_filename")
    artifact_id = config.get("artifacts", service_name)
    logging_config = ""
    if log_config_filename:
        logging_config = f"/data/{artifact_id}/config/{log_config_filename}"
        # Automatically add -Dlogging.config if not present
        # Note: some apps use -Dlog4j.configurationFile, etc., but -Dlogging.config is common for spring boot/grails
        if "-Dlogging.config" not in java_opts:
            java_opts += f" -Dlogging.config={logging_config}"

    # 4. Add Spring Boot config location and name defaults
    # This allows users to mount a config file to /data/{artifact_id}/config/application-local-config.yml
    # and have it override the default configuration.
    if "-Dspring.config.additional-location" not in java_opts:
        java_opts += f" -Dspring.config.additional-location=/data/{artifact_id}/config/"

    if "-Dspring.config.name" not in java_opts:
        java_opts += " -Dspring.config.name=application,application-local-config"

    # Standard mapping
    cache_bypass = str(int(time.time()))
    mapping = {
        "SERVICE_NAME": service_name,
        "SERVICE_NAME_UPPER": service_name.upper().replace("-", "_"),
        "DESCRIPTION": config.get("description", ""),
        "VERSION": config.get("version", "latest"),
        "JAVA_VERSION": str(config.get("java_version")),
        "CACHE_BYPASS": cache_bypass,
        "ARTIFACT_ID": config.get("artifacts", service_name),
        "EXTENSION": config.get("extension", "war"),
        "CLASSIFIER": config.get("classifier", ""),
        "REPO": config.get("repository", ""),
        "BRANCH": config.get("branch", "master"),
        "LOG_DIR": config.get("log_dir", ""),
        "LOG_CONFIG_FILENAME": log_config_filename or "",
        "LOGGING_CONFIG": logging_config,
        "JAVA_OPTS": java_opts.strip(),
        "PORT": str(config.get("port", 8080)),
        "REGISTRY": config.get("registry", DEFAULT_REGISTRY)
        + (
            "/"
            if config.get("registry") and not config.get("registry").endswith("/")
            else ""
        ),
        "JAVA_BASE_IMAGE": config.get(
            "java_base_image", f"eclipse-temurin:{config.get('java_version')}-jre-jammy"
        )
        if str(config.get("java_version")).lower() != "none"
        else "",
        "APP_ARGS": config.get("app_args", ""),
        "EXTRA_APT_PACKAGES": " ".join(config.get("extra_apt_packages", [])),
        "MAVEN_PROFILES": config.get("maven_profiles", ""),
        "BUILD_DIR": config.get("build_dir", "."),
        "COMMIT": config.get("commit", "HEAD"),
        "BUILD_TOOL": config.get("build_tool", "gradle"),
        "BUILD_METHOD": config.get("build_method", "nexus"),
        "BASE_IMAGE": config.get("base_image", ""),
        "RUN_USER": config.get("run_user", "root"),
        "JDK_STEPS": derived_jdk_steps(config),
        "SERVICE_USER": config.get("name", service_name)
        if " " not in config.get("name", service_name)
        else service_name,
    }

    if config.get("log_config_filename"):
        artifact_id = mapping["ARTIFACT_ID"]
        filename = config["log_config_filename"]
        mapping["LOGGING_CONFIG"] = f"/data/{artifact_id}/config/{filename}"

    # Safe substitution
    try:
        t = Template(template_content)
        dockerfile_content = t.safe_substitute(mapping)

        with open(os.path.join(build_path, "Dockerfile"), "w") as f:
            f.write(dockerfile_content)

    except Exception as e:
        print(f"Error generating Dockerfile: {e}")
        sys.exit(1)


def build_service(service_name, service_config, dry_run=False, no_cache=False):
    """Build the docker image"""

    version = service_config.get("version", "latest")
    registry = service_config.get("registry", DEFAULT_REGISTRY)
    image_name = f"{registry}/{service_name}:{version}"

    print(
        f"\n🚀 Processing {service_name} ({version}) using {service_config.get('build_method')}..."
    )

    # Prepare build directory
    build_path = os.path.join(BUILD_DIR_BASE, service_name)
    if os.path.exists(build_path):
        shutil.rmtree(build_path)
    os.makedirs(build_path)

    # Generate Dockerfile
    generate_dockerfile(service_name, service_config, build_path)

    # Copy scripts/download-artifact.sh to build context
    scripts_dest = os.path.join(build_path, "scripts")
    os.makedirs(scripts_dest, exist_ok=True)
    src_script = os.path.join(TEMPLATES_DIR, "scripts", "download-artifact.sh")
    dest_script = os.path.join(scripts_dest, "download-artifact.sh")

    if os.path.exists(src_script):
        shutil.copy(src_script, dest_script)
    else:
        print(
            f"Warning: {src_script} not found. Build might fail if using Nexus method."
        )

    # The runtime stage runs scripts/ca-distrust.sh (CA roots distrusted after a compromise)
    # and scripts/security-upgrade.sh (pending distro updates, brotli minimum).
    for runtime_script in ("ca-distrust.sh", "security-upgrade.sh"):
        shutil.copy(
            os.path.join(TEMPLATES_DIR, "scripts", runtime_script),
            os.path.join(scripts_dest, runtime_script),
        )

    # Gradle init script the repo-branch/repo-commit stages pass with --init-script
    # (keeps ALA artifacts off repo.grails.org, which answers the lookups with 429).
    shutil.copy(
        os.path.join(TEMPLATES_DIR, "scripts", "grails-repo-filter.gradle"),
        os.path.join(scripts_dest, "grails-repo-filter.gradle"),
    )

    # Copy settings.xml if it exists in templates, else create default
    src_settings = os.path.join(TEMPLATES_DIR, "settings.xml")
    dest_settings = os.path.join(build_path, "settings.xml")
    if os.path.exists(src_settings):
        shutil.copy(src_settings, dest_settings)
        print(f"   ℹ️  Copied settings.xml to {build_path}")
    else:
        # Create minimal settings
        with open(dest_settings, "w") as f:
            f.write(
                '<settings xmlns="http://maven.apache.org/SETTINGS/1.0.0"><mirrors/></settings>'
            )
    if dry_run:
        print(f"   ✅ Dockerfile generated in {build_path}")
        print(f"   [Dry Run] Would build: {image_name}")
        for tag in service_config.get("additional_tags", []):
            print(f"   [Dry Run] Would tag: {registry}/{service_name}:{tag}")
        return

    # Docker Build Command
    cmd = [
        "docker",
        "build",
        "-t",
        image_name,
        "--build-arg",
        f"BUILD_METHOD={service_config['build_method']}",
        "--build-arg",
        f"VERSION={version}",
        "--build-arg",
        f"BUILD_DIR={service_config.get('build_dir', '.')}",
        "--build-arg",
        f"COMMIT={service_config.get('commit', 'HEAD')}",
        "--build-arg",
        f"CACHE_BYPASS={int(time.time())}",
        ".",  # Context is build_path
    ]

    if no_cache or service_config.get("no_cache"):
        cmd.append("--no-cache")

    # A derived image is its upstream base plus updates: with --pull, take the
    # newest base, or the update step would run on a stale copy.
    if service_config.get("build_method") == "derived" and service_config.get("pull"):
        base = service_config["base_image"]
        print(f"   📡 Pulling upstream base image: {base}...")
        try:
            subprocess.check_call(["docker", "pull", "-q", base], stdout=subprocess.DEVNULL)
        except subprocess.CalledProcessError:
            print(f"   ❌ Could not pull {base}")
            return "docker pull base"

    # We DO NOT use --pull directly because it fails with our local builders.
    # Instead, we pull the external runtime base image if requested.
    if service_config.get("pull"):
        java_version = service_config.get("java_version")
        if str(java_version).lower() == "none":
            # Non-Java image (e.g. nginx static): no java base image to pre-pull.
            # Skip the pull step but continue to the build below.
            java_version = None
        elif not java_version:
            print(
                f"   ❌ Error: java_version not defined for {service_name}. Cannot pull base image."
            )
            sys.exit(1)
        if java_version:
            base_image = f"eclipse-temurin:{java_version}-jre-jammy"
            # A --n-tags=10 run is ~214 builds over a handful of Java versions, so
            # pull each base image once per run instead of once per image.
            if base_image in _PULLED_BASE_IMAGES:
                print(f"   📦 Base image already pulled this run: {base_image}")
            else:
                print(f"   📡 Pulling external runtime base image: {base_image}...")
                try:
                    subprocess.check_call(
                        ["docker", "pull", base_image],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    _PULLED_BASE_IMAGES.add(base_image)
                except subprocess.CalledProcessError:
                    print(
                        f"   ⚠️  Warning: Failed to pull base image {base_image}. Build might use local cache."
                    )

    print(f"   🔨 Building {image_name}...")
    stage = "docker build"
    try:
        subprocess.check_call(cmd, cwd=build_path)
        print(f"   ✅ Build successful: {image_name}")

        if service_config["push"]:
            stage = "docker push"
            print(f"   📤 Pushing {image_name}...")
            subprocess.check_call(["docker", "push", image_name])
            print("   ✅ Push successful")

        # Additional Tags (e.g. latest)
        for tag in service_config.get("additional_tags", []):
            tag_name = f"{registry}/{service_name}:{tag}"
            stage = f"docker tag {tag}"
            print(f"   🏷️  Tagging {tag_name}...")
            subprocess.check_call(["docker", "tag", image_name, tag_name])
            if service_config["push"]:
                stage = f"docker push {tag}"
                print(f"   📤 Pushing {tag_name}...")
                subprocess.check_call(["docker", "push", tag_name])

    except subprocess.CalledProcessError:
        # Reported, not fatal: the caller decides, because at --n-tags=10 one bad
        # historical version must not throw away the hours already spent.
        print(f"   ❌ Failed at {stage}: {image_name}")
        return stage

    return None


def main():
    args = docopt(__doc__, version="LA Docker Builder 0.1")

    # Load dependencies
    dependencies_url = args["--dependencies"]
    dependencies = {}
    if deps_utils:
        try:
            dependencies = deps_utils.load_dependencies(dependencies_url)
            if not dependencies:
                print(
                    f"⚠️  Warning: Failed to load dependencies from {dependencies_url}"
                )
        except Exception as e:
            print(f"⚠️  Warning: Error loading dependencies: {e}")
    else:
        print(
            "⚠️  Warning: deps_utils module not found. Dynamic Java versioning disabled."
        )

    # If args are passed, they override default strings.
    # If args['--config'] is None, use default 'build-config.yml'
    config_file = args["--config"] or "build-config.yml"
    defs_file = args["--defs"] or "services-definition.yml"

    config = load_config(config_file, defs_file)

    services_to_build = []

    if args["--all"]:
        services_to_build_names = list(config["services"].keys())
    elif args["--service"]:
        services_to_build_names = args["--service"]
    elif args["--from-file"]:
        from_file = args["--from-file"]
        if not os.path.exists(from_file):
            print(f"Error: File not found: {from_file}")
            sys.exit(1)
        with open(from_file, "r") as f:
            if from_file.endswith(".json"):
                data = json.load(f)
            else:
                data = yaml.safe_load(f)

            # Expecting either a list of names or a dict with a 'services' list
            if isinstance(data, list):
                services_to_build_names = data
            elif isinstance(data, dict) and "services" in data:
                services_to_build_names = data["services"]
            else:
                print(
                    f"Error: Invalid format in {from_file}. Expected list of services."
                )
                sys.exit(1)
    else:
        services_to_build_names = []

    if not services_to_build_names:
        print("No services selected to build. Use --service, --all or --from-file.")
        sys.exit(0)

    # Filter out skipped services
    skip_services = args.get("--skip-service") or []
    if skip_services:
        print(f"   🚫 Skipping services: {skip_services}")
        services_to_build_names = [
            s for s in services_to_build_names if s not in skip_services
        ]

    if not services_to_build_names:
        print("All selected services were skipped. Nothing to build.")
        sys.exit(0)

    # --- EXPANSION PHASE ---
    # Expand services based on versions (e.g. latest -> [1.0.1, 1.0.2])
    expanded_build_list = []  # List of (service_name, final_config)

    for name in services_to_build_names:
        svc_conf = get_service_config(name, config, args)

        is_nexus = svc_conf.get("build_method") == "nexus"
        version = svc_conf.get("version", "latest")

        # Check if we need to deduce versions from Nexus
        # Condition:
        # 1. Method is Nexus
        # 2. Version is 'latest' (meaning user didn't specify a specific version tag)
        # An explicit list of versions, which is what a backfill needs: build
        # exactly these and nothing else. --n-tags can only take the N newest, so
        # reaching an old version means rebuilding everything above it, and every
        # rebuild of a tag orphans the image it replaces. A --n-tags=10 sweep over
        # 23 services left 3102 dangling images and filled the agent's disk.
        list_tags = args.get("--list-tags")
        if is_nexus and list_tags:
            versions = [v.strip() for v in list_tags.split(",") if v.strip()]
            print(f"   ✨ Explicit versions for {name}: {versions}")
            for v in versions:
                v_conf = svc_conf.copy()
                v_conf["version"] = v
                # No `latest` retag: an explicit list is not a statement about
                # which version is current, and moving `latest` to whatever
                # happens to be last in the list would be wrong.
                #
                # Best-effort like any other historical build, so one unbuildable
                # version does not abort a backfill. --strict overrides.
                v_conf["is_newest"] = False
                expanded_build_list.append((name, v_conf))
            continue

        if is_nexus and version == "latest":
            n_tags = int(args.get("--n-tags", 1))
            update_metadata = args.get("--update-metadata", False)
            # All of Nexus' versions, not just the last n: the newest one is the
            # yardstick for which git tags count as unpublished.
            nexus_all = get_nexus_versions(name, svc_conf, 100000, update_metadata)
            selection = plan_versions(name, svc_conf, nexus_all, n_tags, dependencies)
            versions = [item["version"] for item in selection]

            if not versions:
                print(
                    f"   ⚠️  No versions found for {name} in Nexus metadata. Keeping 'latest' (will likely fail)."
                )
                expanded_build_list.append((name, svc_conf))
            else:
                print(f"   ✨ Resolved versions for {name}: {versions}")
                for i, item in enumerate(selection):
                    v_conf = svc_conf.copy()
                    v_conf["version"] = item["version"]
                    if item["source"] == "git":
                        # Same mapping as build_method repo-tags: the tag is the
                        # branch the Dockerfile checks out.
                        v_conf["build_method"] = "repo-branch"
                        v_conf["branch"] = item["tag"]
                        v_conf["java_version"] = item["java_version"]
                    # Tag the last one as latest
                    if i == len(selection) - 1:
                        v_conf["additional_tags"] = ["latest"]
                        v_conf["is_newest"] = True
                    else:
                        # Historical versions are best-effort: old packaging and
                        # old toolchains make some of them unbuildable, and one of
                        # those must not take the whole run down with it.
                        v_conf["is_newest"] = False
                    expanded_build_list.append((name, v_conf))

        elif svc_conf.get("build_method") == "repo-tags":
            version_arg = svc_conf.get("version", "latest")

            # If branch is explicitly provided, skip tag expansion and use repo-branch
            if args.get("--branch"):
                print(
                    f"   ℹ️  Branch '{args['--branch']}' specified, skipping tag expansion for {name}"
                )
                svc_conf["build_method"] = "repo-branch"
                expanded_build_list.append((name, svc_conf))
                continue

            if version_arg != "latest":
                # If a specific tag is requested, find it in the tags list (searching a larger pool if needed)
                # or fallback to using the version string as the tag name.
                tags_info = get_github_tags(name, svc_conf, 100)  # Search last 100 tags
                tags_info = [t for t in tags_info if t[0] == version_arg]
                if not tags_info:
                    print(
                        f"   ⚠️  Tag {version_arg} not found in last 100 tags for {name}. Falling back to version name."
                    )
                    tags_info = [(version_arg, version_arg)]
            else:
                n_tags = int(args.get("--n-tags", 1))
                tags_info = get_github_tags(name, svc_conf, n_tags)

            if not tags_info:
                print(f"   ⚠️  No tags found for {name}. Skipping.")
            else:
                if version_arg == "latest":
                    print(
                        f"   ✨ Resolved tags for {name}: {[t[0] for t in tags_info]}"
                    )
                else:
                    print(
                        f"   ✨ Using specific tag for {name}: {tags_info[0][0]} ({tags_info[0][1]})"
                    )

                for i, (version, original_tag) in enumerate(tags_info):
                    v_conf = svc_conf.copy()
                    v_conf["version"] = version
                    # METHOD MAPPING: repo-tags -> repo-branch with tag as branch
                    v_conf["build_method"] = "repo-branch"
                    v_conf["branch"] = original_tag
                    # Tag the last one as latest ONLY if original request was 'latest'
                    if version_arg == "latest" and i == len(tags_info) - 1:
                        v_conf["additional_tags"] = ["latest"]
                    expanded_build_list.append((name, v_conf))

        else:
            # Explicit version or not Nexus
            expanded_build_list.append((name, svc_conf))

    # --- ARTIFACT RESOLUTION PHASE ---
    expanded_build_list, unbuildable = resolve_artifacts(expanded_build_list)

    # --- RESOLVE VALIDATION & JAVA VERSIONS ---
    #
    # Everything from here on drops the offending (service, version) pair instead
    # of aborting. At --n-tags=10 there are ~214 pairs reaching back through old
    # packaging and old toolchains, so an all-or-nothing run never finishes; but a
    # failure on the NEWEST version of a service is still fatal, because that is
    # the one tagged `latest` and a regression there is real. --strict restores
    # the old behaviour for one-off manual builds.
    strict = args.get("--strict")

    def drop(name, conf, reason):
        unbuildable.append(
            {
                "name": name,
                "version": conf.get("version"),
                "reason": reason,
                "is_newest": conf.get("is_newest", True),
            }
        )

    final_build_tasks = []  # (name, config)

    for name, svc_conf in expanded_build_list:
        # Determine Java Version
        if "java_version" not in svc_conf:
            # Try to resolve dynamically
            v = svc_conf.get("version", "latest")
            if deps_utils and dependencies:
                dyn = deps_utils.determine_java_version(name, v, dependencies)
                if dyn:
                    svc_conf["java_version"] = dyn
                else:
                    drop(name, svc_conf, "no Java version in dependencies.yaml")
                    continue
            else:
                drop(
                    name,
                    svc_conf,
                    "no Java version (dependencies.yaml unavailable, pass --java-version)",
                )
                continue

        final_build_tasks.append((name, svc_conf))

    # --- GLOBAL CHECK PHASE ---
    print("\n🔎 Checking Nexus URLs for all selected services...")
    checked_tasks = []

    for name, svc_conf in final_build_tasks:
        version = svc_conf.get("version")
        java_version = svc_conf.get("java_version")

        # Only check if build method is nexus
        if svc_conf.get("build_method") == "nexus":
            success, url = check_nexus_url(name, svc_conf)
            status_icon = "✅" if success else "❌"
            print(f"   {status_icon} {name} ({version}) [Java {java_version}]: {url}")
            if not success:
                drop(name, svc_conf, f"artifact not reachable: {url}")
                continue
        else:
            print(
                f"   ⏭️  {name} ({version}) [Java {java_version}]: Skipped (method: {svc_conf.get('build_method')})"
            )

        checked_tasks.append((name, svc_conf))

    final_build_tasks = checked_tasks

    fatal = [d for d in unbuildable if d["is_newest"]]

    if unbuildable:
        print("\n⚠️  Versions that cannot be built:")
        for entry in unbuildable:
            marker = "❌" if entry["is_newest"] else "  "
            print(f"   {marker} {entry['name']} ({entry['version']}): {entry['reason']}")

    if fatal or (strict and unbuildable):
        print(
            f"\n🛑 Aborting: {len(fatal or unbuildable)} problem(s) on versions that must build."
            if not strict
            else "\n🛑 Aborting: --strict and at least one version cannot be built."
        )
        sys.exit(1)

    if unbuildable:
        print(
            f"\n⚠️  Skipping {len(unbuildable)} historical version(s); "
            f"continuing with {len(final_build_tasks)}.\n"
        )
    else:
        print("\n✅ All Nexus URLs validated. Proceeding...\n")

    if not final_build_tasks:
        print("🛑 Nothing left to build.")
        sys.exit(1)

    if args["--check"]:
        print("🏁 Check-only mode: Validation successful. Exiting.")
        sys.exit(0)

    # --- BUILD PHASE ---
    built = []
    build_failures = []

    for name, svc_conf in final_build_tasks:
        # Ensure builder exists before building the service
        registry = svc_conf.get("registry", DEFAULT_REGISTRY)
        java_version = svc_conf.get("java_version", DEFAULT_JAVA_VERSION)
        tool = svc_conf.get("build_tool", "gradle")
        build_method = svc_conf.get("build_method", "repo-branch")

        # debian-package services install from apt and derived ones start from an
        # upstream image: no builder image needed
        if build_method not in ("debian-package", "derived"):
            ensure_builders(
                registry,
                java_version,
                tool,
                args.get("--build-builders"),
                args.get("--pull"),
                dry_run=args["--dry-run"],
            )

        failed_stage = build_service(
            name, svc_conf, args["--dry-run"], args["--no-cache"]
        )

        if failed_stage:
            build_failures.append(
                {
                    "name": name,
                    "version": svc_conf.get("version"),
                    "reason": f"failed at {failed_stage}",
                    "is_newest": svc_conf.get("is_newest", True),
                }
            )
            if strict:
                print("\n🛑 Aborting: --strict and a build failed.")
                sys.exit(1)
        else:
            # The same default build_service() tags with: a repo-branch service
            # has no version and is pushed as `latest`. A bare get() wrote
            # "None" here, and the CVE gate then scanned an image that does not
            # exist (build #384: namematching, sensitive-data, sds-static-home).
            built.append(
                (
                    name,
                    svc_conf.get("version", "latest"),
                    str(svc_conf.get("java_version", "")),
                )
            )

    # --- WHAT THIS RUN BUILT ---
    # The Image Tests stage used to probe a fixed pair (userdetails, cas), so in
    # every run that did not include them it printed "no sampled service" and
    # skipped. Writing down what was built lets it test something real instead,
    # and the tag matters: a --list-tags run does not move `latest`.
    if not args["--dry-run"] and built:
        manifest = os.path.join(BUILD_DIR_BASE, BUILT_IMAGES_FILE)
        with open(manifest, "w") as handle:
            for name, version, java in built:
                handle.write(f"{name}\t{version}\t{java}\n")

    # --- SUMMARY ---
    # A run at --n-tags=10 is ~214 images over many hours. Without this the log is
    # unreadable and there is no way to tell what was actually published.
    print("\n" + "━" * 60)
    print(f"📊 Summary: {len(built)} built, {len(unbuildable)} skipped, "
          f"{len(build_failures)} failed")
    print("━" * 60)

    if unbuildable:
        print(f"\n⏭️  Skipped ({len(unbuildable)}):")
        for entry in unbuildable:
            print(f"   - {entry['name']} ({entry['version']}): {entry['reason']}")

    if build_failures:
        print(f"\n❌ Failed ({len(build_failures)}):")
        for entry in build_failures:
            print(f"   - {entry['name']} ({entry['version']}): {entry['reason']}")

    fatal_builds = [f for f in build_failures if f["is_newest"]]
    if fatal_builds:
        print(
            f"\n🛑 {len(fatal_builds)} failure(s) on the newest version of a service."
        )
        sys.exit(1)

    if build_failures:
        print("\n⚠️  Only historical versions failed; the newest of each service is fine.")

    print("")


if __name__ == "__main__":
    main()
