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
                    docker build -t ${IMAGE_NAME}:${IMAGE_TAG} -t ${IMAGE_NAME}:latest .
                    # No registry in this single-node k3s lab — import the
                    # image straight into k3s's containerd instead of
                    # pushing anywhere. If a registry gets added later,
                    # replace this with `docker push` + an image pull
                    # secret in the deploy manifests.
                    docker save ${IMAGE_NAME}:${IMAGE_TAG} | sudo k3s ctr images import -
                    docker save ${IMAGE_NAME}:latest      | sudo k3s ctr images import -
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

                    kubectl -n ${NAMESPACE} set image deployment/grc-dashboard dashboard=${IMAGE_NAME}:${IMAGE_TAG}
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
