"""Cases for the runner's tests: the record file gets a bad line while the run is under way."""

from openroi_llm_conformance.cases.support import Context, case, fail


@case("USG-1", level="L1")
def test_a_case_that_runs_before_the_file_goes_bad(conformance: Context) -> None:
    response = conformance.call(conformance.tenants[0], "chat-basic")
    if response.status_code != 200:
        fail("the call was not answered with 200")
    # Wait for the target's own record of this call first. The target writes it after it
    # has answered, and two writers appending to one file at the same moment can overwrite
    # each other.
    if conformance.record_of(response.request.headers["x-request-id"]) is None:
        fail("the target wrote no record of the call")
    source = conformance.require_records()
    with source.path.open("a", encoding="utf-8", newline="\n") as file:
        file.write("this line is not a record\n")


@case("USG-4", level="L2")
def test_a_case_that_reads_the_bad_file(conformance: Context) -> None:
    response = conformance.call(conformance.tenants[0], "chat-basic")
    conformance.record_of(response.request.headers["x-request-id"])
