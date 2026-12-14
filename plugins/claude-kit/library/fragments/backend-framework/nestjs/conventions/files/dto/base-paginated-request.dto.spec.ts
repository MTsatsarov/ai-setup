import { plainToInstance } from 'class-transformer';
import { validateSync } from 'class-validator';
import {
  BasePaginatedRequestDto,
  FilterOperator,
  SortDescriptorDto,
} from './base-paginated-request.dto';

const toRequest = (query: Record<string, unknown>) =>
  plainToInstance(BasePaginatedRequestDto, query);

describe('BasePaginatedRequestDto', () => {
  it('defaults to the first page of 20 with no filters or sorters', () => {
    const request = toRequest({});

    expect(validateSync(request)).toHaveLength(0);
    expect(request.page).toBe(1);
    expect(request.pageSize).toBe(20);
    expect(request.filters).toEqual([]);
    expect(request.sorters).toEqual([]);
    expect(request.skip).toBe(0);
  });

  it('coerces query-string numbers and computes skip from them', () => {
    const request = toRequest({ page: '3', pageSize: '25' });

    expect(validateSync(request)).toHaveLength(0);
    expect(request.skip).toBe(50);
  });

  it.each([
    ['page below 1', { page: '0' }],
    ['pageSize above 200', { pageSize: '201' }],
    ['non-integer page', { page: '1.5' }],
  ])('rejects %s', (_label, query) => {
    expect(validateSync(toRequest(query))).not.toHaveLength(0);
  });

  it('reads descending "false" as false, not as a truthy string', () => {
    const sorter = plainToInstance(SortDescriptorDto, {
      field: 'name',
      descending: 'false',
    });

    expect(validateSync(sorter)).toHaveLength(0);
    expect(sorter.descending).toBe(false);
  });

  it('validates nested filters and rejects an unknown operator', () => {
    const valid = toRequest({
      filters: [{ field: 'name', operator: FilterOperator.Contains, value: 'a' }],
    });
    const invalid = toRequest({
      filters: [{ field: 'name', operator: 'Matches' }],
    });

    expect(validateSync(valid)).toHaveLength(0);
    expect(validateSync(invalid)).not.toHaveLength(0);
  });
});
