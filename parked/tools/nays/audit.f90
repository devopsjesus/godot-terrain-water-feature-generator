! Local, benchmark-only observer and explicit experimental boundary controls.
! Compiled into a separate generated copy; never into the unmodified solver.
module terrain_water_audit
  use, intrinsic :: ieee_arithmetic, only: ieee_is_finite
  use common_hh, only: nx, ny, dt, time, dxi, det, j_qb_vec, jrep, csm, &
       j_qbqs, j_collaps, j_zb
  use common_cmxy, only: x, y, eta, sj, eta_zb, xi_x, xi_y, et_x
  use common_cmhq, only: hs
  use common_cmc, only: ycn
  use common_cmuvp, only: ux
  use common_cmqxe, only: q_xi, q_et
  use common_cmqb, only: qb_xi, qb_et
  use common_cmtst, only: qsu, usta
  use common_cmsui, only: ijo_in
  use c_transport_m, only: quc, qvc
  use sus_profile, only: alf_s
  implicit none
  private
  public :: audit_initialize, audit_record, audit_water_flux, audit_suspended_flux
  public :: audit_bedload_flux, audit_pickup, audit_suspended_boundary, audit_prescribed
  public :: audit_at_end
  logical :: audit_prescribed = .false.
  real(8) :: end_time_s = -1d0, settling_m_s = -1d0
  real(8) :: inlet_suspended_fraction = -1d0, inlet_bedload_m2_s = -1d0
  real(8) :: entrainment_scale = 1d0, bedload_scale = 1d0
  real(8) :: water_in = 0d0, water_out = 0d0
  real(8) :: bed_in = 0d0, bed_out = 0d0, suspended_in = 0d0, suspended_out = 0d0
  real(8), allocatable :: area(:,:), initial_bed(:,:)
  integer :: ledger
  logical :: first_record = .true.
contains
  subroutine audit_initialize(settling, porosity, bank_mode, confluence_mode, mixed_mode)
    real(8), intent(inout) :: settling
    real(8), intent(in) :: porosity
    integer, intent(in) :: bank_mode, confluence_mode, mixed_mode
    integer :: control, status
    namelist /benchmark/ end_time_s, settling_m_s, inlet_suspended_fraction, &
         inlet_bedload_m2_s, audit_prescribed, entrainment_scale, bedload_scale
    open(newunit=control, file='benchmark.nml', status='old', action='read', iostat=status)
    if (status /= 0) error stop 'Missing benchmark.nml'
    read(control, nml=benchmark, iostat=status)
    close(control)
    if (status /= 0) error stop 'Invalid benchmark.nml'
    if (.not. all(ieee_is_finite([end_time_s, settling_m_s, inlet_suspended_fraction, &
         inlet_bedload_m2_s, entrainment_scale, bedload_scale]))) error stop 'Nonfinite benchmark controls'
    if (end_time_s <= 0d0 .or. settling_m_s <= 0d0 .or. entrainment_scale <= 0d0 &
         .or. bedload_scale <= 0d0) &
         error stop 'Nonpositive benchmark controls'
    if (inlet_suspended_fraction < 0d0 .or. inlet_suspended_fraction >= 1d0 .or. &
         inlet_bedload_m2_s < 0d0) error stop 'Invalid sediment supply'
    if (nx < 4 .or. ny < 2 .or. dt <= 0d0 .or. time /= 0d0) &
         error stop 'Unsupported benchmark dimensions or start time'
    if (jrep /= 0 .or. j_qb_vec /= 0 .or. bank_mode /= 0 .or. j_collaps /= 0 .or. &
         confluence_mode /= 0 .or. mixed_mode /= 0 .or. csm /= 1d0) &
         error stop 'Audit requires static, uniform-grain, nonperiodic MORFAC=1 geometry'
    if (j_qbqs < 1 .or. j_qbqs > 2) error stop 'Unsupported transport mode'
    if (j_zb /= 1) error stop 'Audit requires explicit finite erodible-bed elevations'
    if (maxval(abs(xi_y(1:nx,1:ny))) > 1d-12 .or. &
         maxval(abs(et_x(1:nx,1:ny))) > 1d-12) error stop 'Audit requires a rectangular grid'
    if (any(ijo_in(1:nx,1:ny) /= 0)) error stop 'Audit does not support obstacles'
    if (porosity <= 0d0 .or. porosity >= 1d0) error stop 'Invalid porosity'
    if (audit_prescribed) then
      settling = settling_m_s
      if (j_qbqs == 2) ycn = inlet_suspended_fraction
    else if (entrainment_scale /= 1d0 .or. bedload_scale /= 1d0) then
      error stop 'Pickup calibration must be explicitly enabled'
    endif
    allocate(area(2:nx-1,1:ny), initial_bed(2:nx-1,1:ny))
    area = dxi*det/sj(2:nx-1,1:ny)
    if (.not. all(ieee_is_finite(area)) .or. any(area <= 0d0)) &
         error stop 'Invalid control-volume cell areas'
    initial_bed = eta(2:nx-1,1:ny)
    open(newunit=ledger, file='native_budget.csv', status='new', action='write')
    write(ledger,'(A)') 'time_s,column_m3,bed_bulk_change_m3,suspended_m3,'// &
         'water_in_m3,water_out_m3,bed_in_m3,bed_out_m3,suspended_in_m3,suspended_out_m3,'// &
         'minimum_depth_m,minimum_alluvium_m,maximum_bed_change_m'
  end subroutine

  subroutine tally(flux, incoming, outgoing)
    real(8), intent(in) :: flux
    real(8), intent(inout) :: incoming, outgoing
    incoming = incoming + max(flux, 0d0)*dt
    outgoing = outgoing + max(-flux, 0d0)*dt
  end subroutine

  subroutine audit_water_flux()
    integer :: i, j
    if (time >= end_time_s - dt*1d-6) return
    do j=1,ny
      call tally(q_xi(1,j)*det, water_in, water_out)
      call tally(-q_xi(nx-1,j)*det, water_in, water_out)
    enddo
    do i=2,nx-1
      call tally(q_et(i,0)*dxi, water_in, water_out)
      call tally(-q_et(i,ny)*dxi, water_in, water_out)
    enddo
  end subroutine

  subroutine audit_pickup()
    if (audit_prescribed) qsu = qsu*entrainment_scale
  end subroutine

  subroutine audit_suspended_boundary()
    ycn(0:1,1:ny) = inlet_suspended_fraction
  end subroutine

  subroutine audit_suspended_flux()
    integer :: i, j
    if (time >= end_time_s - dt*1d-6) return
    do j=1,ny
      call tally(quc(1,j)*det, suspended_in, suspended_out)
      call tally(-quc(nx-1,j)*det, suspended_in, suspended_out)
    enddo
    do i=2,nx-1
      call tally(qvc(i,0)*dxi, suspended_in, suspended_out)
      call tally(-qvc(i,ny)*dxi, suspended_in, suspended_out)
    enddo
  end subroutine

  subroutine audit_bedload_flux()
    integer :: i, j
    if (audit_prescribed) then
      qb_xi(0:nx,1:ny) = qb_xi(0:nx,1:ny)*bedload_scale
      qb_et(1:nx,0:ny) = qb_et(1:nx,0:ny)*bedload_scale
      do j=1,ny
        ! Convert physical supply per unit width into the native contravariant face flux.
        qb_xi(1,j) = inlet_bedload_m2_s*xi_x(1,j)
      enddo
    endif
    if (time >= end_time_s - dt*1d-6) return
    do j=1,ny
      call tally(2d0*qb_xi(1,j)/(sj(1,j)+sj(2,j))*det, bed_in, bed_out)
      call tally(-2d0*qb_xi(nx-1,j)/(sj(nx-1,j)+sj(nx,j))*det, bed_in, bed_out)
    enddo
    do i=2,nx-1
      call tally(2d0*qb_et(i,0)/(sj(i,0)+sj(i,1))*dxi, bed_in, bed_out)
      call tally(-2d0*qb_et(i,ny)/(sj(i,ny)+sj(i,ny+1))*dxi, bed_in, bed_out)
    enddo
  end subroutine

  subroutine audit_record(output_step)
    logical, intent(in) :: output_step
    real(8) :: column, suspension, bed_change
    if (time > end_time_s + dt*1d-6) return
    if (.not. all(ieee_is_finite(eta(2:nx-1,1:ny))) .or. &
         .not. all(ieee_is_finite(hs(2:nx-1,1:ny))) .or. &
         .not. all(ieee_is_finite(ycn(2:nx-1,1:ny)))) &
         error stop 'Nonfinite native control-volume state'
    if (any(hs(2:nx-1,1:ny) < 0d0) .or. any(ycn(2:nx-1,1:ny) < 0d0) .or. &
         any(ycn(2:nx-1,1:ny) >= 1d0)) error stop 'Invalid native depth or concentration'
    if (any(eta(2:nx-1,1:ny)-eta_zb(2:nx-1,1:ny) < -1d-8)) &
         error stop 'Native bed crossed its erodible floor'
    if (any(abs(dxi*det/sj(2:nx-1,1:ny) - area) > 1d-10)) &
         error stop 'Control-volume grid moved'
    if (.not. output_step .and. time < end_time_s - dt*1d-6) return
    column = sum(hs(2:nx-1,1:ny)*area)
    suspension = sum(ycn(2:nx-1,1:ny)*hs(2:nx-1,1:ny)*area)
    bed_change = sum((eta(2:nx-1,1:ny)-initial_bed)*area)
    write(ledger,'(*(ES25.16E3,:,","))') time, column, bed_change, suspension, &
         water_in, water_out, bed_in, bed_out, suspended_in, suspended_out, &
         minval(hs(2:nx-1,1:ny)), &
         minval(eta(2:nx-1,1:ny)-eta_zb(2:nx-1,1:ny)), &
         maxval(abs(eta(2:nx-1,1:ny)-initial_bed))
    flush(ledger)
    if (first_record) then
      call write_cells('native_initial_cells.csv')
      first_record = .false.
    endif
    if (abs(time-end_time_s) < dt*1d-6) call write_cells('native_final_cells.csv')
  end subroutine

  logical function audit_at_end()
    audit_at_end = abs(time-end_time_s) < dt*1d-6
  end function

  subroutine write_cells(filename)
    character(*), intent(in) :: filename
    integer :: cells, i, j
    real(8) :: xc, yc, ratio
    open(newunit=cells, file=filename, status='new', action='write')
    write(cells,'(A)') 'i,j,x_m,y_m,area_m2,bed_m,depth_m,suspended_fraction,'// &
         'velocity_x_m_s,pickup_m_s,nearbed_ratio,bedload_x_m2_s,bedrock_m'
    do j=1,ny
      do i=2,nx-1
        xc = (x(i-1,j-1)+x(i,j-1)+x(i-1,j)+x(i,j))/4d0
        yc = (y(i-1,j-1)+y(i,j-1)+y(i-1,j)+y(i,j))/4d0
        ratio = 0d0
        if (usta(i,j) > 0d0) call alf_s(ratio, 15d0*settling_m_s/usta(i,j))
        write(cells,'(*(ES25.16E3,:,","))') dble(i), dble(j), xc, yc, area(i,j), &
             eta(i,j), hs(i,j), ycn(i,j), ux(i,j), qsu(i,j), ratio, qb_xi(i,j)/xi_x(i,j), eta_zb(i,j)
      enddo
    enddo
    close(cells)
  end subroutine
end module terrain_water_audit
