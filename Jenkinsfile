// grc-access-ai CI/CD — genuinely new pipeline, no prior CI/CD existed in
// this repo (confirmed: no .github/workflows, no Jenkinsfile, no
// .gitlab-ci.yml before this). Scoped to this repo only — does not touch
// keycloak-iam-lab's pipeline or shared Jenkins config beyond what's
// defined here.
//
// Deploy stage applies to the k3s cluster (namespace grc-p1) and is
// gated behind manual approval (`input`) rather than running
// unattended on every build — this repo's workloads reach a live
// Keycloak instance and make real Bedrock/SNS calls, so an unreviewed
// auto-deploy on every commit is a bigger blast radius than this build
// pass wanted to sign up for by default. Revisit once there's a
// non-production realm/account this can safely deploy against on push.
pipeline {
    agent any

    environment {
        IMAGE_NAME = 'grc-access-ai'
        IMAGE_TAG  = "${env.BUILD_NUMBER}"
        NAMESPACE  = 'grc-p1'
    }

    stages {
        stage('Lint') {
            steps {
                sh '''
                    python3 -m venv .ci-venv
                    . .ci-venv/bin/activate
                    pip install --quiet -r requirements.txt
                    # No linter (flake8/ruff/pylint) is configured in
                    # requirements.txt yet — py_compile is a minimal
                    # syntax gate, not a real lint pass. Flagging: add a
                    # real linter as a follow-up decision, not assumed here.
                    python3 -m py_compile certifier/cert_engine.py dashboard/app.py db/init_db.py
                '''
            }
        }

        stage('Test') {
            steps {
                sh '''
                    if [ -z "$(find tests -type f -name '*.py' 2>/dev/null)" ]; then
                        echo "WARNING: tests/ exists but contains no test files. No automated tests run."
                        echo "Flagging for a decision, not blocking the build on it."
                    else
                        . .ci-venv/bin/activate
                        pip install --quiet pytest
                        pytest tests/ -v
                    fi
                '''
            }
        }

        stage('Build') {
            steps {
                sh '''
                    # BuildKit's default docker-container driver builds in an
                    # isolated builder and does not load the result into
                    # Docker's local image store on its own (confirmed via
                    # build log: "No output specified with docker-container
                    # driver... to load image into docker use --load").
                    # Without --load, the docker save below fails with
                    # "image not known".
                    docker build --load -t ${IMAGE_NAME}:${IMAGE_TAG} -t ${IMAGE_NAME}:latest .
                    # No registry in this single-node k3s lab — import the
                    # image straight into k3s's containerd instead of
                    # pushing anywhere. If a registry gets added later,
                    # replace this with `docker push` + an image pull
                    # secret in the deploy manifests.
                    # No sudo: the Jenkins container already runs as root
                    # (documented tradeoff, see build log), and sudo isn't
                    # installed in the image, so `sudo k3s ctr ...` fails
                    # with "sudo: not found".
                    #
                    # No k3s binary either — the Jenkins container only has
                    # the standalone containerd/ctr CLI installed (lighter
                    # weight than the full k3s binary), with k3s's actual
                    # containerd socket mounted in directly. --address
                    # points ctr at that socket explicitly since it's not
                    # the default one the standalone binary expects.
                    #
                    # -n k8s.io is required: ctr defaults to the "default"
                    # containerd namespace, but kubelet only ever reads
                    # from "k8s.io". Without this flag the image imports
                    # successfully but is invisible to kubelet, which then
                    # falls back to a real network pull for "localhost/..."
                    # — and on this node that always fails, since k3s's
                    # Traefik LoadBalancer service DNATs all port 443
                    # traffic (including from localhost) to itself,
                    # answering with a 500/503 instead of a real registry
                    # response. Confirmed live via a stuck ImagePullBackOff.
                    docker save ${IMAGE_NAME}:${IMAGE_TAG} | ctr --address /run/k3s/containerd/containerd.sock -n k8s.io images import -
                    docker save ${IMAGE_NAME}:latest      | ctr --address /run/k3s/containerd/containerd.sock -n k8s.io images import -
                '''
            }
        }

        stage('Deploy approval') {
            steps {
                input message: "Deploy ${IMAGE_NAME}:${IMAGE_TAG} to ${NAMESPACE}?", ok: 'Deploy'
            }
        }

        stage('Deploy') {
            steps {
                sh '''
                    kubectl apply -f k8s/00-namespace.yaml
                    kubectl apply -f k8s/db/statefulset.yaml
                    kubectl apply -f k8s/dashboard/deployment.yaml
                    kubectl apply -f k8s/prometheus/configmap.yaml -f k8s/prometheus/deployment.yaml
                    kubectl apply -f k8s/prometheus/pushgateway.yaml
                    kubectl apply -f k8s/grafana/dashboards-configmap.yaml -f k8s/grafana/deployment.yaml
                    kubectl apply -f k8s/ingress/oauth2-proxy.yaml -f k8s/ingress/traefik-route.yaml

                    # Podman-built local images land in containerd as
                    # localhost/${IMAGE_NAME}, not the bare name (confirmed
                    # via ctr images ls and a live ImagePullBackOff without
                    # this prefix) — matches the localhost/ convention
                    # already used in deployment.yaml's static manifest.
                    kubectl -n ${NAMESPACE} set image deployment/grc-dashboard dashboard=localhost/${IMAGE_NAME}:${IMAGE_TAG}
                    kubectl -n ${NAMESPACE} rollout status deployment/grc-dashboard --timeout=120s
                '''
            }
        }
    }

    post {
        failure {
            echo 'Build/deploy failed — see stage logs above. No automatic rollback configured this wave.'
        }
    }
}
