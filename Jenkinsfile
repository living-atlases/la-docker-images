pipeline {
    agent any

    options {
        disableConcurrentBuilds()
        timestamps()
        buildDiscarder(logRotator(numToKeepStr: '20'))
    }

    parameters {
        string(name: 'SERVICE', defaultValue: 'all', description: "Service(s) to build (comma-separated, or 'all'). Available: ala-bie-hub, ala-hub, ala-namematching-server, ala-sensitive-data-server, ala-sensitive-data-service, alerts, apikey, bie-index, biocache-service, biocollect, cas, cas-management, cassandra, collectory, dashboard, data-quality-filter-service, doi-service, ecodata, elasticsearch, gbif2biocache, geoserver, i18n, image-service, la-airflow-overlay, la-pipelines, logger-service, pdfgen, regions, sds-static-home, sds-webapp2, spatial-hub, spatial-service, specieslist-webapp, userdetails, zookeeper")
        string(name: 'SKIP_SERVICES', defaultValue: '', description: "Service(s) to skip (comma-separated). Available: ala-bie-hub, ala-hub, ala-namematching-server, ala-sensitive-data-server, ala-sensitive-data-service, alerts, apikey, bie-index, biocache-service, biocollect, cas, cas-management, cassandra, collectory, dashboard, data-quality-filter-service, doi-service, ecodata, elasticsearch, gbif2biocache, geoserver, i18n, image-service, la-airflow-overlay, la-pipelines, logger-service, pdfgen, regions, sds-static-home, sds-webapp2, spatial-hub, spatial-service, specieslist-webapp, userdetails, zookeeper")
        string(name: 'N_TAGS', defaultValue: '1', description: 'Number of recent tags to build if version is latest')
        string(name: 'TAG', defaultValue: '', description: 'Version/Tag to build (leave empty for latest/develop)')
        string(name: 'LIST_TAGS', defaultValue: '', description: 'Build exactly these versions, comma-separated (e.g. 1.3,1.4,1.5). For backfilling old tags: N_TAGS can only take the N newest, so reaching an old version means rebuilding everything above it. Does not move `latest`.')
        string(name: 'BRANCH', defaultValue: '', description: 'Git branch for repo-branch builds (optional)')
        string(name: 'BUILD_METHOD', defaultValue: '', description: 'Override the build method (nexus, repo-tags, repo-branch, url). Leave empty for the service default. repo-tags builds a version that exists as a git tag but was never published to Nexus (e.g. alerts 6.2.1); use it with TAG, which then does not move `latest`.')
        string(name: 'JAVA_VERSION', defaultValue: '', description: 'Override the Java version (8, 11, 17, 21). Needed for repo-tags builds: dependencies.yaml only knows the Java of versions it lists.')
        booleanParam(name: 'PUSH', defaultValue: true, description: 'Push images to Docker Hub')
        booleanParam(name: 'DRY_RUN', defaultValue: false, description: 'Dry Run (generate Dockerfiles only)')
        booleanParam(name: 'FORCE_PULL', defaultValue: true, description: 'Pull base images')
        booleanParam(name: 'DEPS_CVE_ENFORCE', defaultValue: true, description: 'Fail the build when check-deps-cve.sh finds a KEV or a critical with a fix in the libraries that ship inside the image and deps-cve-accepted.json does not excuse it (each acceptance has a reason and an expiry). On since 2026-12-03, when that file was filled from build #388. A scan that could not tell (no network, no CISA catalogue) marks the build UNSTABLE either way. Off: report only, UNSTABLE.')
    }

    environment {
        // Build Config
        DOCKER_REGISTRY_CREDS = 'docker-hub-la' // ID of credentials in Jenkins
    }

    stages {
        stage('Validate Sync') {
            steps {
                script {
                    sh './scripts/update_jenkinsfile.py --check'
                    // Both are stdlib only and run before the venv exists, so a
                    // broken template or a broken artifact resolution is caught
                    // in seconds rather than after hours of building.
                    sh './scripts/test-dockerfile-generation.py'
                    sh 'python3 scripts/test_build_logic.py'
                    sh './scripts/test-check-java-cve.sh'
                    sh './scripts/test-check-nginx-cve.sh'
                    sh './scripts/test-check-deps-cve.sh'
                    sh './scripts/test-is-shell-cmd.sh'
                }
            }
        }

        stage('Setup Environment') {
            steps {
                script {
                    sh '''
                        if [ ! -d venv ]; then
                            python3 -m venv venv
                        fi
                        ./venv/bin/pip install -q -r requirements.txt
                    '''
                    // Twice in two days a broken agent was reported as 23
                    // broken services: DNS gone on 2026-11-01 (#281-#292),
                    // BuildKit's snapshot metadata inconsistent on 2026-11-02
                    // (#295-#311, TASK-5 again). This probes both before the
                    // run starts, clears the build cache when that is what is
                    // wrong, and otherwise stops with the real reason.
                    sh './scripts/check-build-agent.sh'
                }
            }
        }

        stage('Build & Push') {
            steps {
                script {
                    def args = []
                    
                    if (params.SERVICE && params.SERVICE != 'all') {
                        params.SERVICE.split(',').each { svc ->
                            def s = svc.trim()
                            if (s) args << "--service=${s}"
                        }
                    } else {
                        args << "--all"
                    }

                    if (params.SKIP_SERVICES) {
                        params.SKIP_SERVICES.split(',').each { svc ->
                            def s = svc.trim()
                            if (s) args << "--skip-service=${s}"
                        }
                    }

                    if (params.N_TAGS) {
                        args << "--n-tags=${params.N_TAGS}"
                    }

                    if (params.TAG) args << "--tag=${params.TAG}"
                    if (params.LIST_TAGS) args << "--list-tags=${params.LIST_TAGS}"
                    if (params.BRANCH) args << "--branch=${params.BRANCH}"
                    if (params.BUILD_METHOD) args << "--build-method=${params.BUILD_METHOD}"
                    if (params.JAVA_VERSION) args << "--java-version=${params.JAVA_VERSION}"
                    if (params.DRY_RUN) args << "--dry-run"
                    if (params.FORCE_PULL) args << "--pull"
                    if (params.PUSH && !params.DRY_RUN) args << "--push"

                    // -u: build.py's progress lines are block-buffered otherwise,
                    // so in an 8-hour run they all flush at once with a single
                    // timestamp. In #266 that made it impossible to tell which
                    // push each registry error belonged to.
                    def buildCmd = "./venv/bin/python -u build.py ${args.join(' ')}"

                    if (params.PUSH && !params.DRY_RUN) {
                        // Docker credentials go in the workspace, not in the
                        // agent's shared ~/.docker/config.json. `docker logout`
                        // there is global: any other job on this agent that logs
                        // out while we are still pushing leaves every later push
                        // with "insufficient_scope: authorization failed" -- 4
                        // images lost in #266, 10 in #265, and this job's own
                        // logout was doing the same to them. cleanWs() in post
                        // takes the directory away with the workspace.
                        withEnv(["DOCKER_CONFIG=${env.WORKSPACE}/.docker"]) {
                            withCredentials([usernamePassword(credentialsId: env.DOCKER_REGISTRY_CREDS, usernameVariable: 'DH_USER', passwordVariable: 'DH_PASS')]) {
                                // DOCKER_CONFIG is also where the CLI looks for
                                // its plugins, so a bare new directory would hide
                                // a per-user buildx and drop every build back to
                                // the legacy builder, where --mount=type=cache
                                // does not exist. Keep whatever the agent has.
                                sh '''
                                    mkdir -p "$DOCKER_CONFIG"
                                    chmod 700 "$DOCKER_CONFIG"
                                    if [ -d "$HOME/.docker/cli-plugins" ] && [ ! -e "$DOCKER_CONFIG/cli-plugins" ]; then
                                        ln -s "$HOME/.docker/cli-plugins" "$DOCKER_CONFIG/cli-plugins"
                                    fi
                                    docker buildx version || echo "no buildx plugin: builds will use the legacy builder"
                                '''
                                sh 'echo $DH_PASS | docker login -u $DH_USER --password-stdin'
                                try {
                                    sh buildCmd
                                } finally {
                                    sh 'docker logout'
                                }
                            }
                        }
                    } else {
                        sh buildCmd
                    }
                }
            }
        }

        stage('Image Tests') {
            when {
                expression { !params.DRY_RUN }
            }
            steps {
                script {
                    // security-upgrade.sh, which every runtime stage runs, in real
                    // base images: a vulnerable brotli must fail, the upgrade fix it.
                    // Exit 2: no case failed, but some could not run (the distro
                    // archive or the registry was unreachable). That proves
                    // nothing about the code, so it marks the run UNSTABLE and
                    // the image tests below still run (gh-14).
                    def upgradeRc = sh(script: './scripts/test-security-upgrade.sh', returnStatus: true)
                    if (upgradeRc == 2) {
                        unstable('test-security-upgrade.sh: some cases were inconclusive (network or registry), not failed')
                    } else if (upgradeRc != 0) {
                        error("test-security-upgrade.sh failed (exit ${upgradeRc})")
                    }
                    // A sample, not all ~214 images: starting a container to
                    // check that a JAVA_OPTS override reaches the JVM (gh-3)
                    // costs a minute or so per image.
                    //
                    // The sample used to be the fixed pair userdetails and cas,
                    // so any run without them printed "no sampled service" and
                    // tested no image at all -- which is every --list-tags run,
                    // since those rebuild one service. build.py now writes down
                    // what it built and the last line is tested, whatever
                    // service that is. Last, not first: build/<service> is
                    // rewritten per version, so only the final one still has
                    // its Dockerfile, which run-container-tests.sh reads.
                    //
                    // The tag comes from the manifest too: `latest` would be
                    // wrong, because a --list-tags run does not move it and the
                    // test would check an image this run never touched.
                    // Which image, and at which tag, is decided by
                    // pick-image-to-test.py, where it can be unit-tested:
                    // picking in Groovy here would only be exercised by a real
                    // build of the pipeline. It prints nothing when this run
                    // built no Java service.
                    def pick = sh(
                        script: './scripts/pick-image-to-test.py',
                        returnStdout: true
                    ).trim()
                    if (pick) {
                        echo "Testing ${pick.replace(' ', ':')}"
                        sh "REGISTRY=livingatlases ./scripts/run-container-tests.sh ${pick}"
                        // The libraries that ship INSIDE the image (the jars in
                        // the war, the npm tree), which no other check here
                        // looks at: test-security-upgrade.sh covers the OS
                        // packages of the base, and the fleet's weekly image
                        // scan sees these only days after the push.
                        //
                        // EVERY image this run built, not the sampled one: a
                        // container test costs a minute per image and that is
                        // why it samples, but this scan took 45 s on the
                        // biggest image here (geoserver, 2.36 GB), so skipping
                        // 32 of 33 images would be a blind spot for no reason.
                        // The Java filter does not apply either: geoserver
                        // ships PyPI packages and a data container can ship an
                        // npm tree.
                        //
                        // Exit 2 means the scan did not work (no network, no
                        // CISA catalogue), which is reported, never taken for a
                        // clean image.
                        def built = sh(
                            script: './scripts/pick-image-to-test.py --all',
                            returnStdout: true
                        ).trim()
                        def depsBad = []
                        def depsUnknown = []
                        for (String row : built.split('\n')) {
                            if (!row?.trim()) { continue }
                            def image = "livingatlases/${row.trim().replace(' ', ':')}"
                            def rc = sh(
                                script: "./scripts/check-deps-cve.sh ${image}",
                                returnStatus: true
                            )
                            if (rc == 1) {
                                depsBad << image
                            } else if (rc != 0) {
                                depsUnknown << "${image} (exit ${rc})"
                            }
                        }
                        // Exit 1, a finding nobody accepted, fails the build when
                        // enforcing. Exit 2 does not: it says the scan could not
                        // run (api.osv.dev or the CISA catalogue unreachable), the
                        // same kind of outage that used to fail a good build in
                        // test-security-upgrade.sh (gh-14). It is UNSTABLE, never
                        // green. A broken accept file, the other exit 2, is caught
                        // before any build by test_build_logic.py in Validate Sync.
                        if (depsBad && params.DEPS_CVE_ENFORCE) {
                            error("check-deps-cve.sh blocking: ${depsBad.join(', ')}" +
                                  (depsUnknown ? "; could not tell: ${depsUnknown.join(', ')}" : ""))
                        }
                        // unstable, not a green log line: in report-only
                        // mode an echo in a passing build is read by nobody,
                        // and the whole point is that this gets looked at.
                        if (depsBad) {
                            unstable("check-deps-cve.sh blocking (report only, DEPS_CVE_ENFORCE off): " +
                                     depsBad.join(', '))
                        }
                        if (depsUnknown) {
                            unstable("check-deps-cve.sh could not tell: ${depsUnknown.join(', ')}")
                        }
                    } else {
                        echo "Nothing from this run to test."
                    }
                }
            }
        }
    }

    post {
        always {
            cleanWs()
            // Every rebuild of a tag leaves the image it replaced untagged, and
            // nothing here ever collected them. A --n-tags=10 sweep over 23
            // services left 3102 dangling images and filled the agent's 295GB
            // containerd volume, which then failed every build on the box until
            // it was pruned by hand (126GB reclaimed).
            //
            // Dangling images only: tagged images are the layer cache that keeps
            // subsequent builds cheap, and `prune -a` would take those too, on a
            // shared agent. Build cache is trimmed at a week, so recent layers
            // survive. Never fails the build -- a full disk should surface as the
            // build error it causes, not as a cleanup step going red.
            sh 'docker image prune -f || true'
            sh 'docker builder prune -f --filter until=168h || true'
            sh 'df -h /var/lib/containerd | tail -1 || true'
        }
        success {
            echo "Build successful!"
        }
        failure {
            echo "Build failed!"
        }
    }
}
