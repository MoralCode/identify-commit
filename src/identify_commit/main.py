import argparse
import sys
import tempfile
import pygit2
from pygit2 import discover_repository, Repository
import logging
from pathlib import Path
from .helpers import find_high_frequency_files, is_likely_git_url

logger = logging.getLogger(__name__)

# how many commits the user is willing to manually check
# AKA how many commits should we narrow the search down to before considering the result acceptable
MANUAL_CHECK_THRESHOLD = 5
MAX_COMMIT_DISPLAY = 10

def print_matches(logger, commits):
    commits = list(commits)
    count = len(commits)
    msg = f"Found {len(commits)}"
    if count > MAX_COMMIT_DISPLAY:
        msg += f" (truncated to {MAX_COMMIT_DISPLAY})"
        commits = commits[:MAX_COMMIT_DISPLAY]
    msg += " matching commits:"
    logger.debug(msg)
    logger.debug(commits)

def filter_commits_for_blob(repo:pygit2.Repo, commits:list[pygit2.Walker], target_blob_id):
    matching_commits = []
    # 3. Replicates: xargs with ls-tree checking for blob match
    for commit in commits:
        try:
            # tree.peel(pygit2.Tree, path) or walking the tree recursively
            # To efficiently search the tree, we can walk the commit's tree entries
            found = False
            stack = [(commit.tree, "")]
            while stack:
                current_tree, current_path = stack.pop()
                for entry in current_tree:
                    if entry.id == target_blob_id:
                        found = True
                        break
                    # If it's a subdirectory, push it to stack for recursive search
                    elif entry.type_str == "tree":
                        stack.append((repo[entry.id], entry.name))
                if found:
                    break

            if found:
                matching_commits.append(commit)
        except Exception:
            continue

    return matching_commits


def identify_candidate_commits(repo:pygit2.Repo, commits:list[pygit2.Walker], candidate_files, logger):

    # start out assuming every commit is a match
    matching_commits = list(commits)
    
    # pick a file with high frequency updates
    for local_file_path in candidate_files:
        logger.debug(f"Evaluating file: {local_file_path}")
        # relative_filepath = local_file_path.relative_to(local_dir)
        # logger.debug(relative_filepath)
        # in_repo_filepath = temp_dir.joinpath(relative_filepath)
        # logger.debug(in_repo_filepath)

        # copy the file to the current repo
        # apparrently not needed as the hashing works without the phyle being in the repo????
        
        # get its hash
        # 1. Replicates: git hash-object <file>
        target_blob_id = pygit2.hashfile(local_file_path)
        logger.debug(
            f"Target blob OID (hash-object):"
            f" {target_blob_id} ({str(target_blob_id)})"
        )

        # filter commits list by blob id
        matching_commits_new = filter_commits_for_blob(repo, matching_commits, target_blob_id)
        print_matches(logger, matching_commits_new)

        # if 0: pick another
        if len(matching_commits_new) == 0:
            logger.info("Skipping file because it doesn't match any known versions")
            logger.debug(f"We ran out of viable commits to check before finding a definitive match. One of the input files (likely {local_file_path}) may not be byte-for-byte match for any of its versions in this repo. Before checking this file we had {len(matching_commits)} candidate matches")
        else:
            matching_commits = matching_commits_new
        
        
        if len(matching_commits) <= MANUAL_CHECK_THRESHOLD:
            return matching_commits
    return matching_commits
        

def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Find commits containing a specific local file blob using libgit2."
        )
    )
    parser.add_argument("repo_location", help="URL or filepath to the git repository the files came from")
    parser.add_argument(
        "--local-dir", help="Path to the directory of the local files, Defaults to the current directory", default="."
    )
    parser.add_argument('--level',
                    default='info',
                    help='Provide logging level. Example --loglevel debug, default=info' )
    parser.add_argument('--all-branches',
                    action="store_true",
                    help='If present, this flag widens the search to include all commits, not just commits on the main branch' )

    args = parser.parse_args()

    logging.basicConfig( level=args.level.upper() )
    logger.info( 'Logging now setup.' )

    local_dir = Path(args.local_dir)

    if not Path.exists(local_dir):
        raise FileNotFoundError(f"Local dir not found: {local_dir}")

    # make temp dir
    with tempfile.TemporaryDirectory() as temp_dir:

        repo_location = args.repo_location
        local_dir = Path(args.local_dir)

        if is_likely_git_url(repo_location):
            repo_url = repo_location

            # clone repo
            logger.info(f"Cloning repository from {repo_url}...")
            repo = pygit2.clone_repository(repo_url, temp_dir, bare=True)
            # the clone happens directly into temp_dir per observation

        else:
            repository_path = discover_repository(repo_location)
            if repository_path is None:
                raise ValueError("Provided repo path did not lead to a valid repository")
            logger.info(f"Using existing repository at {repository_path}...")
            repo = Repository(repository_path)

        # get commits list
        walker = repo.walk(None, pygit2.enums.SortMode.TIME)
        if args.all_branches:
            logger.info("Walking all commits (--all)...")
            pushed_commits = set()
            for refname in repo.references:
                try:
                    ref = repo.lookup_reference(refname)
                    # Recursively peel any reference (branches, tags, remotes) to a Commit
                    commit = ref.peel(pygit2.Commit)
                    if commit and commit.id not in pushed_commits:
                        walker.push(commit.id)
                        pushed_commits.add(commit.id)
                except Exception:
                    # Skip references that cannot be peeled to a commit (e.g., notes, empty refs)
                    pass
        else:
            # Default behavior: start from HEAD if the repository is not empty
            logger.info("Walking commits on the main branch...")
            try:
                if not repo.head_is_unborn:
                    walker.push(repo.head.target)
                    walker.simplify_first_parent()
            except Exception:
                logger.warning("Could not resolve HEAD target.")
        
        matching_commits = identify_candidate_commits(
            repo,
            walker,
            find_high_frequency_files(local_dir),
            logger)

        if len(matching_commits) <= MANUAL_CHECK_THRESHOLD:
            for match in matching_commits:
                logger.info(match)
        else:
            logger.info(f"Ran out of files to check before narrowing down the list of commits. Found {len(matching_commits)} potential matching commits with the files provided")