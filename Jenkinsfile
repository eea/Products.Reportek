// Run the whole suite in a throw-away container with REPORTEK_DEPLOYMENT set,
// since some code (and tests) only behave as CDR or BDR when it is.
// python-cas (the bdr-cas extra, the versions of the BDR image) is installed
// so that the EU Login tests run instead of being skipped.
def runTests(String deployment) {
  node(label: 'docker') {
    def container = "${env.BUILD_TAG}-base-z5-tests-${deployment.toLowerCase()}"
    try {
      def git_cmd = env.CHANGE_ID ?
          "git clone ${env.GIT_SRC} /opt/zope/src/Products.Reportek && cd /opt/zope/src/Products.Reportek && git fetch origin pull/${env.CHANGE_ID}/head && git checkout FETCH_HEAD" :
          "git clone --branch ${env.BRANCH_NAME} --single-branch ${env.GIT_SRC} /opt/zope/src/Products.Reportek"

      withEnv(["GIT_CMD=${git_cmd}", "CONTAINER_NAME=${container}", "DEPLOYMENT=${deployment}"]) {
        sh '''
            docker pull eeacms/reportek-base-dr:latest
            docker run -i --name="${CONTAINER_NAME}" \
                -e GIT_NAME="${GIT_NAME}" \
                -e GIT_BRANCH="${BRANCH_NAME}" \
                -e GIT_CHANGE_ID="${CHANGE_ID}" \
                -e REPORTEK_DEPLOYMENT="${DEPLOYMENT}" \
                eeacms/reportek-base-dr:latest \
                sh -c "mkdir -p /opt/zope/src && ${GIT_CMD} && /opt/zope/bin/python -m ensurepip && /opt/zope/bin/python -m pip install --no-deps -e /opt/zope/src/Products.Reportek && /opt/zope/bin/python -m pip install --no-deps python-cas==1.6.0 defusedxml==0.7.1 && rm -rf /opt/zope/lib/python3.12/site-packages/Products/Reportek && /docker-entrypoint.sh tests"
        '''
      }
    } finally {
      sh "docker rm -v ${container} || true"
    }
  }
}

pipeline {
  agent any

  environment {
        GIT_NAME = "Products.Reportek"
        GIT_SRC = "https://github.com/eea/Products.Reportek.git"
        SONARQUBE_TAGS = "bdr.eionet.europa.eu,cdr.eionet.europa.eu,cdrtest.eionet.europa.eu,cdrsandbox.eionet.europa.eu"
    }

 stages {

      stage('RuffFix Code') {
        when {
          not { buildingTag() }
        }
      steps {
            node(label: 'docker') {
              script {
                if ( env.BRANCH_NAME != "develop" || env.CHANGE_ID ) {
                  return
                }
                checkout scm
                fix_result = sh(script: '''docker run --pull=always --name="$BUILD_TAG-ruff-fix" -e GIT_SRC="https://github.com/eea/$GIT_NAME.git" -e GIT_NAME="$GIT_NAME" -e GIT_BRANCH="$BRANCH_NAME" -e EXCLUDE_LIST="Extensions,extensions,skins,extras" -e GIT_CHANGE_ID="$CHANGE_ID" eeacms/ruff fix-all ''', returnStatus: true)
                sh '''docker cp $BUILD_TAG-ruff-fix:/code/$GIT_NAME .'''
                sh '''cp -rf $GIT_NAME/* .'''
                sh '''rm -rf $GIT_NAME'''
                sh '''docker rm -v $BUILD_TAG-ruff-fix'''
                FOUND_FIX = sh(script: '''git diff --name-only '*.py' | wc -l''', returnStdout: true).trim()

                if (FOUND_FIX != '0') {
                  withCredentials([string(credentialsId: 'eea-jenkins-token', variable: 'GITHUB_TOKEN')]) {
                    sh '''sed -i "s|url = .*|url = https://eea-jenkins:$GITHUB_TOKEN@github.com/eea/$GIT_NAME.git|" .git/config'''
                  }
                  sh '''git fetch origin $GIT_BRANCH:$GIT_BRANCH'''
                  sh '''git checkout $GIT_BRANCH'''
                  sh '''git add -- '*.py' '''
                  sh '''git commit -m "style: Automated code fix" '''
                  sh '''git push --set-upstream origin $GIT_BRANCH'''
                  sh '''exit 1'''
                }
              }
            }
          }
       }


    stage('Cosmetics') {
      when {
        not { buildingTag() }
      }
      steps {
        parallel(

          "JS Hint": {
            node(label: 'docker') {
              script {
                catchError(buildResult: 'SUCCESS', stageResult: 'UNSTABLE') {
                  sh '''docker run -i --rm --name="$BUILD_TAG-jshint" -e GIT_SRC="$GIT_SRC" -e GIT_NAME="$GIT_NAME" -e GIT_BRANCH="$BRANCH_NAME" -e GIT_CHANGE_ID="$CHANGE_ID" eeacms/jshint'''
                }
              }
            }
          },

          "CSS Lint": {
            node(label: 'docker') {
              script {
                catchError(buildResult: 'SUCCESS', stageResult: 'UNSTABLE') {
                  sh '''docker run -i --rm --name="$BUILD_TAG-csslint" -e GIT_SRC="$GIT_SRC" -e GIT_NAME="$GIT_NAME" -e GIT_BRANCH="$BRANCH_NAME" -e GIT_CHANGE_ID="$CHANGE_ID" eeacms/csslint'''
                }
              }
            }
          }

        )
      }
    }

    stage('Code') {
      when {
        not { buildingTag() }
      }
      steps {
        parallel(

          "ZPT Lint": {
            node(label: 'docker') {
              sh '''docker run -i --rm --name="$BUILD_TAG-zptlint" -e GIT_BRANCH="$BRANCH_NAME" -e ADDONS="$GIT_NAME" -e DEVELOP="src/$GIT_NAME" -e GIT_CHANGE_ID="$CHANGE_ID" eeacms/plone-test:4 zptlint'''
            }
          },

          "JS Lint": {
            node(label: 'docker') {
              sh '''docker run -i --rm --name="$BUILD_TAG-jslint" -e GIT_SRC="$GIT_SRC" -e GIT_NAME="$GIT_NAME" -e GIT_BRANCH="$BRANCH_NAME" -e GIT_CHANGE_ID="$CHANGE_ID" eeacms/jslint4java'''
            }
          },

          "i18n": {
            node(label: 'docker') {
              sh '''docker run -i --rm --name=$BUILD_TAG-i18n -e GIT_SRC="$GIT_SRC" -e GIT_NAME="$GIT_NAME" -e GIT_BRANCH="$BRANCH_NAME" -e GIT_CHANGE_ID="$CHANGE_ID" eeacms/i18ndude'''
            }
          },


          "Ruff": {
            node(label: 'docker') {
              script {
                sh '''docker run --pull=always --name="$BUILD_TAG-ruff-fix" -e GIT_SRC="https://github.com/eea/$GIT_NAME.git" -e GIT_NAME="$GIT_NAME" -e GIT_BRANCH="$BRANCH_NAME" -e GIT_CHANGE_ID="$CHANGE_ID" -e EXCLUDE_LIST="Extensions,extensions,skins,extras"  eeacms/ruff check'''
                }
              }
          }
        )
      }
    }

    stage('Tests') {
      when {
        not { buildingTag() }
      }
      steps {
        parallel(

          "Tests CDR": {
            script { runTests('CDR') }
          },

          "Tests BDR": {
            script { runTests('BDR') }
          },

          "Coverage": {
            node(label: 'docker') {
              script {
                try {
                    def git_cmd = env.CHANGE_ID ?
                        "git clone ${env.GIT_SRC} /opt/zope/src/Products.Reportek && cd /opt/zope/src/Products.Reportek && git fetch origin pull/${env.CHANGE_ID}/head && git checkout FETCH_HEAD" :
                        "git clone --branch ${env.BRANCH_NAME} --single-branch ${env.GIT_SRC} /opt/zope/src/Products.Reportek"

                    withEnv(["GIT_CMD=${git_cmd}", "CONTAINER_NAME=${env.BUILD_TAG}-base-z5-coverage"]) {
                        sh '''
                            docker pull eeacms/reportek-base-dr:latest
                            docker run -i --name="${CONTAINER_NAME}" \
                                -e GIT_NAME="${GIT_NAME}" \
                                -e GIT_BRANCH="${BRANCH_NAME}" \
                                -e GIT_CHANGE_ID="${CHANGE_ID}" \
                                eeacms/reportek-base-dr:latest \
                                sh -c "mkdir -p /opt/zope/src && ${GIT_CMD} && /opt/zope/bin/python -m ensurepip && /opt/zope/bin/python -m pip install --no-deps -e /opt/zope/src/Products.Reportek && /opt/zope/bin/python -m pip install --no-deps python-cas==1.6.0 defusedxml==0.7.1 && rm -rf /opt/zope/lib/python3.12/site-packages/Products/Reportek && bash /opt/zope/src/Products.Reportek/extras/coverage-all.sh"
                            mkdir -p xunit-reports/CDR xunit-reports/BDR
                            docker cp "${CONTAINER_NAME}:/opt/zope/src/${GIT_NAME}/xunit-CDR/testreports/." xunit-reports/CDR/ || true
                            docker cp "${CONTAINER_NAME}:/opt/zope/src/${GIT_NAME}/xunit-BDR/testreports/." xunit-reports/BDR/ || true
                            docker cp "${CONTAINER_NAME}:/opt/zope/src/${GIT_NAME}/coverage.xml" coverage.xml || true
                        '''
                    }
                    stash name: "xunit-reports", includes: "xunit-reports/**/*.xml"
                    stash name: "coverage.xml", includes: "coverage.xml"
                } finally {
                    sh """docker rm -v ${env.BUILD_TAG}-base-z5-coverage || true"""
                }
                // the entrypoint never fails on test failures, so fail the build here
                def results = junit 'xunit-reports/**/*.xml'
                if (results.failCount > 0) {
                    error "${results.failCount} of ${results.totalCount} tests failed (CDR + BDR runs)"
                }
              }
            }
          }
        )
      }
    }

    stage('Report to SonarQube') {
      when {
        not { buildingTag() }
        anyOf {
          branch 'master'
          branch 'develop'
          changeRequest()
        }
      }
      steps {
        node(label: 'docker') {
          script{
            // get the code
            checkout scm
            // get the result of the tests that were run in a previous Jenkins test
            dir("xunit-reports") {
               unstash "xunit-reports"
             }
            // get the result of the cobertura test
             unstash "coverage.xml"
            // get the sonar-scanner binary location
            def scannerHome = tool 'SonarQubeScanner';
            // get the nodejs binary location
            def nodeJS = tool 'NodeJS11';
            // run with the SonarQube configuration of API and token
            withSonarQubeEnv('Sonarqube') {
                // make sure you have the same path to the code as in the coverage report
                 sh '''sed -i "s|/opt/zope/src/$GIT_NAME|$(pwd)|g" coverage.xml'''
                // run sonar scanner; no coverage asked of the one-off update
                // scripts, the translation tools and the cron scripts
                // the Eionet site styles (www/static/eionet) are not analysed
                sh "export PATH=$PATH:${scannerHome}/bin:${nodeJS}/bin; sonar-scanner -Dsonar.python.coverage.reportPaths=coverage.xml -Dsonar.sources=./Products/ -Dsonar.coverage.exclusions=**/updates/**,**/locales/**,**/scripts/** -Dsonar.exclusions=**/www/static/eionet/** -Dsonar.projectKey=$GIT_NAME -Dsonar.projectName=$GIT_NAME -Dsonar.branch.name=$BRANCH_NAME"
                sh '''try=2; while [ \$try -gt 0 ]; do curl -s -XPOST -u "${SONAR_AUTH_TOKEN}:" "${SONAR_HOST_URL}api/project_tags/set?project=${GIT_NAME}-${BRANCH_NAME}&tags=${SONARQUBE_TAGS},${BRANCH_NAME}" > set_tags_result; if [ \$(grep -ic error set_tags_result ) -eq 0 ]; then try=0; else cat set_tags_result; echo "... Will retry"; sleep 60; try=\$(( \$try - 1 )); fi; done'''
            }
          }
        }
      }
    }

    stage('Pull Request') {
      when {
        not {
          environment name: 'CHANGE_ID', value: ''
        }
        environment name: 'CHANGE_TARGET', value: 'master'
      }
      steps {
        node(label: 'docker') {
          script {
            if ( env.CHANGE_BRANCH != "develop" &&  !( env.CHANGE_BRANCH.startsWith("hotfix")) ) {
                error "Pipeline aborted due to PR not made from develop or hotfix branch"
            }
           withCredentials([string(credentialsId: 'eea-jenkins-token', variable: 'GITHUB_TOKEN')]) {
            sh '''docker run -i --rm --name="$BUILD_TAG-gitflow-pr" -e GIT_CHANGE_BRANCH="$CHANGE_BRANCH" -e GIT_CHANGE_AUTHOR="$CHANGE_AUTHOR" -e GIT_CHANGE_TITLE="$CHANGE_TITLE" -e GIT_TOKEN="$GITHUB_TOKEN" -e GIT_BRANCH="$BRANCH_NAME" -e GIT_CHANGE_ID="$CHANGE_ID" -e GIT_ORG="$GIT_ORG" -e GIT_NAME="$GIT_NAME" eeacms/gitflow'''
           }
          }
        }
      }
    }

    stage('Release') {
      when {
        allOf {
          environment name: 'CHANGE_ID', value: ''
          branch 'master'
        }
      }
      steps {
        node(label: 'docker') {
          withCredentials([[$class: 'UsernamePasswordMultiBinding', credentialsId: 'eea-jenkins', usernameVariable: 'EGGREPO_USERNAME', passwordVariable: 'EGGREPO_PASSWORD'],string(credentialsId: 'eea-jenkins-token', variable: 'GITHUB_TOKEN'),[$class: 'UsernamePasswordMultiBinding', credentialsId: 'pypi-jenkins', usernameVariable: 'PYPI_USERNAME', passwordVariable: 'PYPI_PASSWORD']]) {  //betterleaks:allow
            sh '''docker pull eeacms/gitflow; docker run -i --rm --name="$BUILD_TAG-gitflow-master" -e GIT_BRANCH="$BRANCH_NAME" -e EGGREPO_USERNAME="$EGGREPO_USERNAME" -e EGGREPO_PASSWORD="$EGGREPO_PASSWORD" -e GIT_NAME="$GIT_NAME"  -e PYPI_USERNAME="$PYPI_USERNAME"  -e PYPI_PASSWORD="$PYPI_PASSWORD" -e GIT_ORG="$GIT_ORG" -e GIT_TOKEN="$GITHUB_TOKEN" eeacms/gitflow'''
          }
        }
      }
    }

  }

  post {
    always {
      script {
        def url = "${env.BUILD_URL}/display/redirect"
        def status = currentBuild.currentResult
        def subject = "${status}: Job '${env.JOB_NAME} [${env.BUILD_NUMBER}]'"
        def details = """<h1>${env.JOB_NAME} - Build #${env.BUILD_NUMBER} - ${status}</h1>
                         <p>Check console output at <a href="${url}">${env.JOB_BASE_NAME} - #${env.BUILD_NUMBER}</a></p>
                      """
        emailext (subject: subject, attachLog: true, compressLog: true, to: 'eea-edw-c-team-alerts@googlegroups.com', body: details)
      }
    }
  }
}
