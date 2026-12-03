// SPDX-License-Identifier: UNLICENSED
pragma solidity 0.8.38;

/// Grant and revocation record for secrets that OMC hands to a job.
/// The chain stores who may receive which committed secret for which job and
/// until when. It never stores the secret or its ciphertext: `commitment` is a
/// salted SHA-256 whose salt travels only inside the off-chain envelope.
/// Local development chain only; no upgrade, token or public deployment path.
contract SecretGrant {
    uint64 public constant MAX_TTL = 1 days;
    struct Grant {
        address granter;
        address recipient;
        bytes32 commitment;
        bytes32 job;
        uint64 grantedAt;
        uint64 expiresAt;
        uint64 revokedAt;
    }
    mapping(bytes32 => Grant) private grants;
    event Granted(bytes32 indexed id, address indexed granter, address indexed recipient,
                  bytes32 commitment, bytes32 job, uint64 expiresAt);
    event Revoked(bytes32 indexed id, address indexed granter, bytes32 reason);

    function grant(bytes32 id, address recipient, bytes32 commitment, bytes32 job, uint64 expiresAt) external {
        require(id != bytes32(0) && commitment != bytes32(0) && job != bytes32(0), "zero");
        require(recipient != address(0) && recipient != msg.sender, "recipient");
        require(grants[id].granter == address(0), "exists");
        require(expiresAt > block.timestamp && expiresAt <= block.timestamp + MAX_TTL, "expiry");
        grants[id] = Grant(msg.sender, recipient, commitment, job, uint64(block.timestamp), expiresAt, 0);
        emit Granted(id, msg.sender, recipient, commitment, job, expiresAt);
    }

    /// Only the granter withdraws. A revoked grant is never reactivated.
    function revoke(bytes32 id, bytes32 reason) external {
        Grant storage g = grants[id];
        require(g.granter == msg.sender, "granter");
        require(g.revokedAt == 0, "revoked");
        g.revokedAt = uint64(block.timestamp);
        emit Revoked(id, msg.sender, reason);
    }

    /// Raw record. Callers compare `expiresAt` with their own clock: a view
    /// call on an idle development chain does not see wall-clock time advance.
    function read(bytes32 id) external view returns (Grant memory) {
        return grants[id];
    }
}
