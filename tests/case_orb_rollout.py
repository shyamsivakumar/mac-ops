import plistlib
import unittest
from pathlib import Path


class OrbRolloutTests(unittest.TestCase):
    def test_all_coordinator_jobs_enable_only_mapped_mac_repos(self):
        repos = {'strategy-replay-workbench', 'fantasy-football-toolkit', 'scripture-scroll', 'scrapers', 'sams-llm-wiki', 'alpha-agent'}
        root = Path(__file__).resolve().parents[1] / 'coordinator' / 'launchd'
        for job in root.glob('*.plist'):
            env = plistlib.loads(job.read_bytes())['EnvironmentVariables']
            self.assertEqual(env['ORB_DISPATCH'], '1', job.name)
            self.assertEqual(set(env['ORB_REPOS'].split(',')), repos, job.name)
        self.assertTrue(repos.isdisjoint({'mac-ops', 'CineJar', 'catalouge', 'openscan', 'recoup', 'tunerise', 'Concerning'}))
