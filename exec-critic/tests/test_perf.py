import os
import time
import unittest

from exec_critic import closure, model

import helpers


class PerfTest(helpers.RepoTestCase):
    def test_import_graph_on_many_files(self):
        base = self.temp_dir("ec-perf-")
        repo = os.path.join(base, "repo")
        os.makedirs(repo)
        helpers.write(repo, "src/pkg/__init__.py", "")
        for index in range(400):
            helpers.write(repo, "src/pkg/mod_%03d.py" % index, "VALUE = %d\n" % index)
        chain = "\n".join("from pkg.mod_%03d import VALUE as V%d" % (index, index)
                          for index in range(400))
        helpers.write(repo, "tests/test_all.py", chain + "\n\ndef test_x():\n    pass\n")
        bundle = model.Bundle(helpers.make_bundle(
            frozen_paths=["tests/test_all.py"],
            editable_paths=["src/pkg/mod_000.py"],
            under_test=["src/pkg/mod_000.py"],
            pythonpath=["src"]))
        started = time.time()
        info = closure.compute(bundle, repo)
        elapsed = time.time() - started
        self.assertLess(elapsed, 20.0)
        self.assertGreater(len(info["closure"]), 300)


if __name__ == "__main__":
    unittest.main()
