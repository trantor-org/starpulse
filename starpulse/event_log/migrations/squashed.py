"""The revision ids the squashes deleted: a store that records one is older than the baseline, and is refused.

A squash adds every id it deletes and keeps the head's, which its baseline takes. Ids below 0120 were numbered in order."""

SQUASHED = frozenset(f"{number:04}" for number in range(1, 120)) | frozenset(
    """
    0d12b4b14b75 0df6061643d3 17708bd670af 20a8f31739a7 31f0d13fe7ac 3a7d1c5e9b28 3a9e5c71d4b8 457db0776d1c
    4aec4004eced 4e8b2d6f1a93 55766ee35e3a 5c1e8a7d2b94 5d1f0c7a9b42 5f1649741b28 5f1c0a9d7e3b 6b2e9f41c7d3
    6f1c9e2a7d34 782dc198010a 8283542e3c92 8b26433ee2d7 8c1f5a7d2e94 9058d09444b0 9431fca65254 9d2e4b6a1c85
    a3f7c1d9e582 a3f7c1e9b5d2 a3f9c2d71b58 a3f9c6d1e8b4 a7c3e91d5b20 a7c3e9f5b2d1 a7c4e91f3b26 a7d2c4e6f018
    a7d3c915e2b6 a7d3f10c8e24 a8d4c2e6f0b1 b3d6f1a8c492 b3d7f1a5c902 b3e9c1a47d52 b6d2f81c4a37 b6d2f8a4c0e1
    b7d3e1a9c452 b7d41e9a2c56 b7e1d3a95c20 b8d2f4a6c1e3 b8f3a6d2c914 b9c4e1a7d325 c1f4a8d27e93 c1f8d3a95b2e
    c3b20a2478a5 c3e7a1f95d28 c3e9a7f1d5b8 c4a8f2b6d1e3 c4d81f2a7b36 c4e8a1b7d3f9 c5d1e8a47b36 c5e1a7d39b24
    c5e1a9d3f7b2 c5f7a1d3b9e2 c7a41e90d3b8 c7a41e9d2b58 c8e1a4d7f302 c8e4a1d7b305 c9f4a2e7b816 cab2726986d2
    d4a9c2e7b153 d5a2c8e61f47 d5e8a3b71f04 d5f2a9c1b7e3 d7b3e9a1c5f2 d9a3e5b1c702 e0dce0a84a28 e2b6d9a41c75
    e2b8d4f6a1c3 e4a7b2c91d06 e4c1a9f7b260 e6b3a9d1c752 e7b3a9c1d584 e8b2d5c9a417 f2c8d4a6b913 f4b8d2a60c19
    f8c2a6d4b913 fdf0d6f58982
    """.split()  # noqa: SIM905 - a list literal would spend a line on each id
)
