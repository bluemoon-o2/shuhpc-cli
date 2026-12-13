"""shuhpc-cli — command-line tool for the Shanghai University Ziqiang 5000 (HPC5000)
supercomputing platform.
"""

__version__ = "0.2.0"

from shuhpc.client import ShuhpcClient

__all__ = ["ShuhpcClient", "__version__"]
